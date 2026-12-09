"""The composer of the Valencia events (T-143): one run, end to end, with stub sources.

``src/etl/news/valencia_events_etl.py`` asks every source once, merges what they give into one record per
event and per session, completes each record and writes the file the tab and the API read. These tests
pin what a user can be burned by: a source that fails or is refused does not take the others down nor
erase what it gave before; a run where nobody answers is a failure and not a "success" over stale data
(T-192); two sessions of one show stay two events; and the moment an event was first detected survives
every later run. No network (``requests.get`` is replaced) and no file outside ``tmp_path``.
"""

import json
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests

from src.config.settings import get_settings
from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.base import ETLError
from src.etl.news.valencia_events import geocode, http, pages
from src.etl.news.valencia_events.categories import CATEGORIES
from src.etl.news.valencia_events.geocode import GEOCODE_CACHE_FILE
from src.etl.news.valencia_events.pages import PAGE_CACHE_FILE
from src.etl.news.valencia_events.records import build_record
from src.etl.news.valencia_events.sources import Source, upv
from src.etl.news.valencia_events.stamps import STAMPS_FILE
from src.etl.news.valencia_events.storage import write_text_atomic
from src.etl.news.valencia_events.zones import ZONE_CENTROIDS
import src.etl.news.valencia_events_etl as composer
from src.etl.news.valencia_events_etl import CARRY_OVER_DAYS, EVENTS_FILE, SOURCE_STATUS_FILE, ValenciaEventsETL
from src.exceptions.base import error_text

MADRID = ZoneInfo("Europe/Madrid")
T1 = datetime(2026, 11, 28, 6, 0, tzinfo=MADRID)  # a Saturday
T2 = T1 + timedelta(days=1)
T1_ISO = "2026-11-28T06:00:00+01:00"
T2_ISO = "2026-11-29T06:00:00+01:00"
MARK = "https://example.test/feeds/marker-of-the-message/"  # what the message of an exception may quote: an address


class _Answer:
    """What Nominatim answers: a 200 with a list of candidates, empty unless a test says otherwise."""

    def __init__(self, candidates: list[dict] | None = None):
        self.candidates = candidates or []
        self.status_code = 200
        self.headers: dict = {}

    def json(self):
        return self.candidates


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path, monkeypatch):
    """Every file the ETL writes goes to tmp_path, never to the data/ of the checkout; Nominatim is never asked."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.setattr(composer, "pause", lambda: None)  # no real waiting between two stubbed sources
    monkeypatch.setattr(geocode, "_pause", lambda seconds: None)  # nor between two stubbed geocode requests
    monkeypatch.setattr(geocode, "_get", lambda url, **kwargs: _Answer())  # Nominatim places nothing here unless a test says otherwise
    monkeypatch.setattr(composer, "madrid_now", lambda: T1)
    http.reset_blocked_hosts()
    yield
    http.reset_blocked_hosts()


def _source(key: str, records: list[dict] | None = None, error: Exception | None = None) -> Source:
    """A stub source that returns ``records`` or raises ``error``, counting its calls in ``fetch.calls``."""

    def fetch(logger=None):
        fetch.calls += 1  # type: ignore[attr-defined]
        if error is not None:
            raise error
        return [dict(record) for record in records or []]

    fetch.calls = 0  # type: ignore[attr-defined]
    return Source(key, f"Agenda {key}", (f"https://{key}.example.invalid/agenda",), fetch)


def _use(monkeypatch, *sources: Source) -> None:
    """Replace the registry by ``sources``, as the orchestrator would know them."""
    monkeypatch.setattr(composer, "SOURCES", tuple(sources))
    monkeypatch.setattr(composer, "SOURCE_BY_KEY", {source.key: source for source in sources})


def _raw(title: str, start: str, source: str = "a", url: str = "", **fields) -> dict:
    """A raw record as a source hands it over; ``start`` is an ISO day, or "" when the source prints none."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return build_record(source=source, title=title, url=url or f"https://{source}.example.invalid/{slug}", start_date=date.fromisoformat(start) if start else None, **fields)


def _etl() -> ValenciaEventsETL:
    etl = ValenciaEventsETL()
    etl.max_retries = 0  # the stubs fail on purpose: no retries, no sleeping
    return etl


def _stored(etl: ValenciaEventsETL) -> list[dict]:
    return json.loads((etl.output_dir / EVENTS_FILE).read_text(encoding="utf-8"))


def _titles(etl: ValenciaEventsETL) -> list[str]:
    return [event["title"] for event in _stored(etl)]


def _silent_a(monkeypatch, *b_records: dict) -> None:
    """Source ``a`` stops answering while ``b`` goes on listing ``b_records``."""
    _use(monkeypatch, _source("a", error=TimeoutError("no answer")), _source("b", list(b_records)))


# --- asking the sources ----------------------------------------------------------------------------


def test_extract_asks_every_source_once_and_reports_each_status(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    ok = _source("ok", [_raw("Concierto", "2026-12-10", "ok")])
    failed = _source("failed", error=TimeoutError(f"no answer from {MARK}"))
    empty = _source("empty", [])
    refused = _source("refused", error=http.SourceBlockedError(MARK + "/agenda", 429, "3600"))
    _use(monkeypatch, ok, failed, empty, refused)
    etl = _etl()

    records = etl.extract()

    assert [record["title"] for record in records] == ["Concierto"]  # only what the source that answered gave
    assert etl.source_status == {"ok": "ok", "failed": "failed", "empty": "empty", "refused": "blocked"}
    assert [source.fetch.calls for source in (ok, failed, empty, refused)] == [1, 1, 1, 1]  # one request per source per run
    # The type of the error alone (T-397): the message of the error quotes an address. The status and the Retry-After stay in sources_status.json
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to fetch Agenda failed: ")] == ["Failed to fetch Agenda failed: TimeoutError"]
    assert "Agenda failed: failed, 0 events" in caplog.text
    assert "Agenda empty: empty, 0 events" in caplog.text
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Agenda refused: ")] == ["Agenda refused: SourceBlockedError. The host is not asked again in this run.", "Agenda refused: blocked, 0 events"]
    assert MARK not in caplog.text
    # The reason kept for sources_status.json (the tooltip of the tab) says what happened: the type of the error, the status
    # and the Retry-After. Not the address of the error's message, which an address can carry a key (T-410).
    assert etl.source_detail == {"ok": "", "failed": "TimeoutError", "empty": "answered with its listing intact and no event (nothing published)", "refused": "HTTP 429 (Retry-After: 3600)"}
    assert MARK not in json.dumps(etl.source_detail)


def test_extract_goes_on_when_one_source_answers(monkeypatch):
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]), _source("failed", error=TimeoutError("no answer")), _source("empty", []))
    etl = _etl()
    assert [record["title"] for record in etl.extract()] == ["Concierto"]
    assert etl.source_status == {"ok": "ok", "failed": "failed", "empty": "empty"}


def test_an_empty_answer_is_a_warning_not_a_success(monkeypatch, caplog):
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]), _source("empty", []))
    _etl().extract()
    assert "Agenda empty answered with its listing intact and no event (nothing published)" in caplog.text


def test_a_changed_page_is_failed_and_says_why(monkeypatch, caplog):
    """"No events published" and "the page changed" are not the same health (T-219): the second is a failure, with the reason."""
    caplog.set_level(logging.INFO)
    changed = _source("changed", error=http.PageChangedError("https://changed.example.invalid/agenda", "div.standard-card"))
    refused = _source("refused", error=http.SourceBlockedError("https://refused.example.invalid/agenda", 403))
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]), changed, refused)

    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    assert etl.source_status == {"ok": "ok", "changed": "failed", "refused": "blocked"}
    # The reason names the page by what it no longer shows and the refusal by its status: the source is named beside it, so
    # the file needs no address (T-410).
    assert etl.source_detail == {"ok": "", "changed": "answered but showed no div.standard-card: the page changed, or lists nothing", "refused": "HTTP 403"}
    assert "Agenda changed: failed - the page changed, or lists nothing" in caplog.text
    entries = {entry["key"]: entry for entry in json.loads((etl.output_dir / SOURCE_STATUS_FILE).read_text(encoding="utf-8"))["sources"]}
    assert entries["changed"]["detail"] == "answered but showed no div.standard-card: the page changed, or lists nothing"
    assert entries["ok"]["detail"] == "" and entries["refused"]["status"] == "blocked"
    assert "://" not in json.dumps(entries)  # the file the tab reads holds no address


MADE_UP = "https://example.invalid/agenda"  # made up: the address of the page that changed below; no site answers it


def test_the_line_of_a_changed_page_names_the_source_and_never_the_address_of_the_page(monkeypatch, caplog):
    """T-446: the line ended with the address of the page that changed, in brackets. The label of the source already names it: the address goes."""
    changed = _source("changed", error=http.PageChangedError(MADE_UP, "div.standard-card"))
    _use(monkeypatch, changed)
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl._fetch_source(changed) == ([], "failed")

    assert [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.ERROR] == ["Agenda changed: failed - the page changed, or lists nothing"]
    assert "example.invalid" not in caplog.text
    assert etl.source_detail == {"changed": "answered but showed no div.standard-card: the page changed, or lists nothing"}  # the file the tab reads, as before


def test_a_local_error_keeps_its_message_when_it_names_no_address(monkeypatch):
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]), _source("broken", error=KeyError("start_date")), _source("dead", error=ValueError(f"page read from {MARK} is not HTML")))

    etl = _etl()
    etl.extract()

    assert etl.source_detail == {"ok": "", "broken": "KeyError: 'start_date'", "dead": "ValueError"}


def test_a_legacy_source_that_goes_dark_is_failed_not_empty(monkeypatch, caplog):
    """Meetup and Eventbrite used to catch every error and return nothing: a dead network read as "no events published"."""
    monkeypatch.setattr(http.requests, "get", lambda url, headers=None, timeout=None: (_ for _ in ()).throw(requests.ConnectionError(MARK)))
    meetup_source = next(source for source in composer.SOURCES if source.key == "meetup.com")

    assert _etl()._fetch_source(meetup_source) == ([], "failed")
    assert [record.getMessage() for record in caplog.records if record.getMessage().startswith("Failed to fetch Meetup: ")] == ["Failed to fetch Meetup: ConnectionError"]
    assert MARK not in caplog.text


def test_a_run_where_nobody_answers_is_a_failure_and_asks_nobody_twice(monkeypatch, caplog):
    """Every source failed, was refused or gave nothing: the run must not count as a success (T-192)."""
    caplog.set_level(logging.INFO)
    first = _source("first", error=TimeoutError("no answer"))
    second = _source("second", [])
    _use(monkeypatch, first, second)
    etl = _etl()

    with pytest.raises(ETLError, match="No Valencia events source gave an event"):
        etl.extract()
    assert "No Valencia events source gave an event (Agenda first: failed, Agenda second: empty). The stored events are kept." in caplog.text

    with pytest.raises(ETLError, match="in this run"):
        etl.extract()  # BaseETL would retry: the second attempt asks nobody again
    assert (first.fetch.calls, second.fetch.calls) == (1, 1)


def test_a_run_where_nobody_answers_leaves_the_stored_events_as_they_are(monkeypatch):
    etl = _etl()
    _use(monkeypatch, _source("a", [_raw("Concierto", "2026-12-10", "a")]))
    etl.load(etl.transform(etl.extract()))
    before = (etl.output_dir / EVENTS_FILE).read_bytes()

    _use(monkeypatch, _source("a", error=TimeoutError("no answer")))
    with pytest.raises(ETLError, match="No Valencia events source gave an event"):
        _etl().run()  # the failure travels through BaseETL.run(): the orchestrator counts it as one
    assert (etl.output_dir / EVENTS_FILE).read_bytes() == before


def test_a_legacy_source_that_swallows_a_refusal_is_still_reported_blocked(monkeypatch):
    """Meetup and Eventbrite catch every error and return nothing: the block list still knows the host."""
    monkeypatch.setattr(http.requests, "get", lambda url, headers=None, timeout=None: _Response(429))
    with pytest.raises(http.SourceBlockedError):
        http.fetch_page("https://www.meetup.com/find/events/")  # another source of the same host, earlier in the run
    swallows = Source("meetup.com", "Meetup", ("https://www.meetup.com/find/events/",), lambda logger=None: [])

    assert _etl()._fetch_source(swallows) == ([], "blocked")
    assert _etl()._fetch_source(Source("other", "Other", ("https://www.example.invalid/",), lambda logger=None: [])) == ([], "empty")


# --- the HTTP helper ---------------------------------------------------------------------------------


class _Response:
    def __init__(self, status: int, content: bytes = b"", headers: dict | None = None):
        self.status_code, self.content, self.headers = status, content, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error")


def _patch_get(monkeypatch, answers: dict[str, int]) -> list[tuple]:
    calls: list[tuple] = []

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers, timeout))
        return _Response(answers[url])

    monkeypatch.setattr(http.requests, "get", fake_get)
    return calls


def test_fetch_page_sends_the_project_s_user_agent_and_returns_the_body(monkeypatch):
    calls = _patch_get(monkeypatch, {"https://www.example.invalid/a": 200})

    assert http.fetch_page("https://www.example.invalid/a") == b""
    assert calls == [("https://www.example.invalid/a", {"User-Agent": WATCHTOWER_USER_AGENT}, http.REQUEST_TIMEOUT_SECONDS)]


def test_a_refused_host_is_not_asked_again_in_the_run(monkeypatch):
    calls = _patch_get(monkeypatch, {"https://www.example.invalid/find": 429, "https://www.example.invalid/other": 200, "https://other.example.invalid/x": 200})

    with pytest.raises(http.SourceBlockedError) as refused:
        http.fetch_page("https://www.example.invalid/find")
    assert (refused.value.status_code, refused.value.host) == (429, "www.example.invalid")
    assert http.blocked_hosts() == {"www.example.invalid"}

    with pytest.raises(http.SourceBlockedError) as again:
        http.fetch_page("https://www.example.invalid/other")  # no request: the host said no
    assert again.value.status_code == 0
    assert http.fetch_page("https://other.example.invalid/x") == b""  # another host is still asked

    assert [url for url, _headers, _timeout in calls] == ["https://www.example.invalid/find", "https://other.example.invalid/x"]
    assert len(calls) == 2

    http.reset_blocked_hosts()
    assert http.blocked_hosts() == set()


def test_the_retry_after_of_a_refusal_is_kept_in_the_error(monkeypatch):
    monkeypatch.setattr(http.requests, "get", lambda url, headers=None, timeout=None: _Response(403, headers={"Retry-After": "86400"}))
    with pytest.raises(http.SourceBlockedError, match=r"HTTP 403 from www.example.invalid \(Retry-After: 86400\)"):
        http.fetch_page("https://www.example.invalid/find")


def test_any_other_error_is_raised_and_does_not_block_the_host(monkeypatch):
    _patch_get(monkeypatch, {"https://www.example.invalid/a": 500, "https://www.example.invalid/b": 404})
    with pytest.raises(requests.HTTPError):
        http.fetch_page("https://www.example.invalid/a")
    with pytest.raises(requests.HTTPError):
        http.fetch_page("https://www.example.invalid/b")
    assert http.blocked_hosts() == set()


# --- one record per event and per session -----------------------------------------------------------


def test_two_sources_of_one_event_are_merged_into_its_most_complete_record(monkeypatch):
    monthly = _source("monthly", [_raw("EL RETRAT DE DORIAN GRAY", "2026-11-28", "monthly")])
    principal = _source("principal", [_raw("El retrat de Dorian Gray", "2026-11-28", "principal", venue="Teatre Martín i Soler", description="Una obra", category="teatro", start_time="19:30")])  # codespell:ignore -- venue name
    _use(monkeypatch, monthly, principal)
    etl = _etl()

    models = etl.transform(etl.extract())

    assert len(models) == 1
    merged = models[0]
    assert (merged.venue, merged.description, merged.category, merged.start_time) == ("Teatre Martín i Soler", "Una obra", "teatro", "19:30")  # codespell:ignore -- venue name
    assert (merged.start_at, merged.start_local, merged.all_day) == ("2026-11-28T19:30:00+01:00", "sáb 28/11/2026 · 19:30", False)
    assert (merged.source, merged.metadata["source_label"]) == ("principal", "Agenda principal")  # the record that carries the clock leads
    assert (monthly.fetch.calls, principal.fetch.calls) == (1, 1)


def test_two_sessions_of_one_show_stay_two_events(monkeypatch):
    evening = _raw("La vida privada de Sherlock Holmes", "2026-11-28", "filmoteca", start_time="18:00")
    night = _raw("La vida privada de Sherlock Holmes", "2026-11-28", "filmoteca", start_time="20:30")
    next_day = _raw("La vida privada de Sherlock Holmes", "2026-11-29", "filmoteca", start_time="20:00")
    _use(monkeypatch, _source("filmoteca", [evening, night, next_day]))
    etl = _etl()

    models = etl.transform(etl.extract())

    assert sorted((model.start_date, model.start_time) for model in models) == [("2026-11-28", "18:00"), ("2026-11-28", "20:30"), ("2026-11-29", "20:00")]
    assert len({model.event_id for model in models}) == 3
    assert [model.price for model in models] == [None, None, None]  # the listing prints no price: none is made up


def test_the_same_meetup_from_both_meetup_sources_is_one_event(monkeypatch):
    """The legacy record carries the clock in its timestamp, the technology one in ``start_time``."""
    page = "https://www.meetup.com/cloud-native-valencia/events/1/"
    legacy = build_record(source="meetup.com", title="Cloud Native Valencia #6", url=page, date_text="2026-12-10T17:00:00.000Z", venue="The Terminal Hub", category="meetup")
    legacy["start_date"] = "2026-12-10"  # as the legacy extractor fills it
    tech = _raw("Cloud Native Valencia #6", "2026-12-10", "meetup.com/tech", url=page, start_time="18:00", category="tech")
    _use(monkeypatch, _source("meetup.com", [legacy]), _source("meetup.com/tech", [tech]))
    etl = _etl()

    models = etl.transform(etl.extract())

    assert len(models) == 1
    assert (models[0].start_local, models[0].category, models[0].venue) == ("jue 10/12/2026 · 18:00", "tech", "The Terminal Hub")


def test_an_undated_record_joins_the_first_dated_one_of_its_title(monkeypatch):
    undated = _raw("Feria de Atracciones", "", "featured")
    dated = _raw("Feria de atracciones", "2026-11-27", "monthly", end_date=date(2027, 1, 24))
    later = _raw("Feria de atracciones", "2027-03-01", "monthly")
    alone = _raw("Sin fecha", "", "featured")
    _use(monkeypatch, _source("featured", [undated, alone]), _source("monthly", [dated, later]))
    etl = _etl()

    models = etl.transform(etl.extract())

    assert sorted((model.title, model.start_date, model.end_date, model.source) for model in models) == [
        ("Feria de atracciones", "2026-11-27", "2027-01-24", "monthly"),  # the dated record leads: its dates are kept
        ("Feria de atracciones", "2027-03-01", "", "monthly"),
        ("Sin fecha", "", "", "featured"),  # nothing to join: kept, undated
    ]


def test_a_category_that_says_nothing_gives_way_to_one_that_says_something(monkeypatch):
    page = "https://www.meetup.com/python-valencia/events/1/"
    weak = _raw("Charla sobre Python", "2026-12-02", "meetup.com", url=page, start_time="19:00", category="meetup")
    specific = _raw("Charla sobre Python", "2026-12-02", "tech", url=page, start_time="19:00", category="tech")
    _use(monkeypatch, _source("meetup.com", [weak]), _source("tech", [specific]))
    etl = _etl()
    models = etl.transform(etl.extract())
    assert len(models) == 1
    assert models[0].category == "tech"


def test_a_record_without_a_date_stays_without_one(monkeypatch):
    """Nothing tells when "Próximamente" happens: it is kept, undated, and sorted after the dated ones (T-193)."""
    soon = build_record(source="featured", title="Próximamente", url="https://www.example.invalid/soon", date_text="Próximamente")
    etl = _etl()
    _use(monkeypatch, _source("featured", [soon, _raw("Concierto", "2026-12-10", "featured")]))
    etl.load(etl.transform(etl.extract()))
    stored = _stored(etl)
    assert [event["title"] for event in stored] == ["Concierto", "Próximamente"]
    undated = stored[1]
    assert (undated["start_date"], undated["start_at"], undated["end_at"], undated["start_local"], undated["date_text"]) == ("", "", "", "", "Próximamente")


# --- what a run writes --------------------------------------------------------------------------------


def test_transform_yields_models_with_real_dates_categories_and_ids(monkeypatch):
    opera = _raw("FRANCO FAGIOLI", "2026-11-28", "lesarts", start_time="19:00", venue="Palau de les Arts", category="música")
    tour = _raw("Museo & Tour del Valencia Basket en el Roig Arena", "2026-12-05", "monthly")
    visit = _raw("Visitas guiadas gratuitas a la torre", "2026-11-28", "monthly", start_time="11:00")
    _use(monkeypatch, _source("lesarts", [opera]), _source("monthly", [tour, visit]))
    etl = _etl()

    models = etl.transform(etl.extract())

    assert sorted(model.title for model in models) == sorted([opera["title"], tour["title"], visit["title"]])
    by_title = {model.title: model for model in models}
    assert by_title[opera["title"]].start_at == "2026-11-28T19:00:00+01:00"
    assert by_title[opera["title"]].zone == "Quatre Carreres"
    assert by_title[tour["title"]].zone == "Quatre Carreres"  # the title names the hall
    free = by_title[visit["title"]]
    assert (free.price, free.is_free, free.start_local) == (0.0, True, "sáb 28/11/2026 · 11:00")
    assert (by_title[opera["title"]].price, by_title[tour["title"]].price) == (None, None)  # no price printed: unknown
    assert len({model.event_id for model in models}) == 3
    assert all(model.category in CATEGORIES for model in models)
    assert all(model.first_detected_at == T1_ISO for model in models)


def test_the_legacy_keyword_pass_feeds_the_vocabulary(monkeypatch):
    """The legacy sources carry a keyword as category: it becomes a value of the vocabulary."""
    titles = ["II ciclo 'Música als Museus'", "Valencia Tech Job Fair Spring 2027", "Talleres de horchata artesanal en Alboraya", "Disfruta de la programación de otoño de L'ETNO"]
    _use(monkeypatch, _source("featured", [_raw(title, "2026-12-10", "featured") for title in titles]))
    etl = _etl()

    by_title = {model.title: model.category for model in etl.transform(etl.extract())}

    assert by_title == {titles[0]: "música", titles[1]: "tech", titles[2]: "gastronomía", titles[3]: "otro"}


def test_a_description_is_kept_only_when_the_source_wrote_one(monkeypatch):
    processed = _etl().process_valencia_events([_raw("Concierto de Navidad", "2026-12-20", "featured"), _raw("Taller", "2026-12-01", "featured", description="Un taller")])
    assert [event["description"] for event in processed] == ["", "Un taller"]


def test_the_optional_fields_of_the_new_sources_pass_through(monkeypatch):
    """Meetup's technology groups add a zoned timestamp next to the clock, as the legacy record of the same event carries it."""
    record = _raw("Noche", "2026-12-01", "feria", start_time="21:00", end_time="23:00", address="Av. de les Fires, 4", tags=["profesional"])  # codespell:ignore -- Spanish
    record["start_datetime"], record["end_datetime"] = "2026-12-01T21:00:00+01:00", "2026-12-01T23:00:00+01:00"
    [processed] = _etl().process_valencia_events([record])
    assert (processed["start_time"], processed["end_time"], processed["address"], processed["tags"], processed["start_datetime"], processed["end_datetime"]) == ("21:00", "23:00", "Av. de les Fires, 4", ["profesional"], "2026-12-01T21:00:00+01:00", "2026-12-01T23:00:00+01:00")  # codespell:ignore -- Spanish


def test_load_writes_the_events_the_state_and_the_status_of_the_sources(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    etl = _etl()
    concert = _raw("Concierto", "2026-12-10", "ok", start_time="19:30")
    _use(monkeypatch, _source("ok", [concert, _raw("Hoy", "2026-11-28", "ok"), _raw("Taller gratuito de cerámica", "2026-11-28", "ok", start_time="12:00"), _raw("Mañana", "2026-11-29", "ok")]), _source("empty", []), _source("failed", error=TimeoutError("no answer")))
    etl.load(etl.transform(etl.extract()))

    stored = _stored(etl)
    assert [event["title"] for event in stored] == ["Hoy", "Taller gratuito de cerámica", "Mañana", "Concierto"]
    assert stored[3]["start_local"] == "jue 10/12/2026 · 19:30"
    assert isinstance(json.loads((etl.output_dir / EVENTS_FILE).read_text(encoding="utf-8")), list)  # the API and the tab read a list
    stamps = json.loads((etl.output_dir / STAMPS_FILE).read_text(encoding="utf-8"))["events"]
    assert sorted(stamps) == sorted(event["event_id"] for event in stored)
    assert stamps[stored[3]["event_id"]] == {"first_detected_at": T1_ISO, "last_seen_at": T1_ISO}
    status = json.loads((etl.output_dir / SOURCE_STATUS_FILE).read_text(encoding="utf-8"))
    assert status["updated_at"] == T1_ISO
    assert status["events"] == 4
    assert [(entry["key"], entry["label"], entry["status"], entry["read"], entry["events"]) for entry in status["sources"]] == [("ok", "Agenda ok", "ok", 4, 4), ("empty", "Agenda empty", "empty", 0, 0), ("failed", "Agenda failed", "failed", 0, 0)]
    assert "Saved 4 events: 1 with a price (1 free); starting today 28/11/2026: 2, tomorrow: 1" in caplog.text
    assert "Agenda ok: ok - 4 read, 4 in the file" in caplog.text
    assert "Agenda failed: failed - 0 read, 0 in the file" in caplog.text
    assert not [path for path in etl.output_dir.iterdir() if path.name.endswith(".tmp")]  # written atomically, nothing left over


def test_load_sorts_by_start_date_and_the_undated_go_last(monkeypatch):
    etl = _etl()
    undated = build_record(source="ok", title="Próximamente", url="https://www.example.invalid/soon")
    _use(monkeypatch, _source("ok", [undated, _raw("Enero", "2027-01-10", "ok"), _raw("Diciembre", "2026-12-10", "ok")]))
    etl.load(etl.transform(etl.extract()))
    assert _titles(etl) == ["Diciembre", "Enero", "Próximamente"]


def test_the_stored_events_carry_the_permanent_flag(monkeypatch):
    """The file says which records are permanent offers (T-219): the API serves them all, the tab hides them behind its switch."""
    etl = _etl()
    _use(monkeypatch, _source("ok", [_raw("Museo", "2026-01-01", "ok", end_date=date(2026, 12, 31)), _raw("Concierto", "2026-12-10", "ok")]))
    etl.load(etl.transform(etl.extract()))

    by_title = {event["title"]: event for event in _stored(etl)}
    assert by_title["Museo"]["is_permanent"] is True and "permanente" in by_title["Museo"]["tags"]
    assert by_title["Concierto"]["is_permanent"] is False


def test_a_run_places_the_records_asking_once_per_place_and_remembers(monkeypatch, caplog):
    """T-219: the coordinates come from Nominatim once per place; the next run finds them in the cache and asks nobody."""
    caplog.set_level(logging.INFO)
    talia = {"lat": "39.4812", "lon": "-0.3763", "name": "Teatro Talía", "display_name": "Teatro Talía, Carrer de Caballeros, Ciutat Vella, València", "category": "amenity", "type": "theatre", "address": {"city": "Valencia"}}
    chabas = {"lat": "39.4790", "lon": "-0.3735", "display_name": "5, Carrer del Historiador Chabás, Ciutat Vella, València", "category": "place", "type": "house", "address": {"city": "Valencia"}}
    answers = {"Teatre Talia, València": [talia], "Carrer del Historiador Chabás 5, Valencia": [chabas]}
    calls: list[str] = []

    def fake_get(url, **kwargs):
        query = kwargs["params"]["q"]
        calls.append(query)
        return _Answer(answers.get(query))

    monkeypatch.setattr(geocode, "_get", fake_get)
    _use(monkeypatch, _source("ok", [_raw("Obra A", "2026-12-10", "ok", venue="Teatre Talia"), _raw("Obra B", "2026-12-11", "ok", venue="Teatre Talia"), _raw("Club", "2026-12-10", "ok", venue="Book Lovers Valencia", address="Carrer del Historiador Chabás 5, Valencia, Valencia"), _raw("Sin sitio", "2026-12-10", "ok"), _raw("Online", "2026-12-10", "ok", tags=["online"])]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    by_title = {event["title"]: event for event in _stored(etl)}
    assert (by_title["Obra A"]["lat"], by_title["Obra A"]["lon"], by_title["Obra A"]["metadata"]["geo_basis"]) == (39.4812, -0.3763, "venue")
    assert (by_title["Obra B"]["lat"], by_title["Obra B"]["lon"]) == (39.4812, -0.3763)  # the same place: the same answer, one request
    assert (by_title["Club"]["lat"], by_title["Club"]["metadata"]["geo_basis"]) == (39.479, "address")  # asked by the address
    assert by_title["Sin sitio"]["lat"] is None and by_title["Sin sitio"]["lon"] is None and "geo_basis" not in by_title["Sin sitio"]["metadata"]  # no zone: no coordinates
    assert by_title["Online"]["lat"] is None and by_title["Online"]["zone"] == "Online"
    assert sorted(calls) == sorted(answers)
    assert "Geocoded 5 events: 2 at their venue, 1 at their address, 0 at the pin of their page, 0 at the centre of their zone, 2 without coordinates; asked Nominatim for 2 place(s) (2 in the cache)" in caplog.text
    cache = json.loads((etl.output_dir / GEOCODE_CACHE_FILE).read_text(encoding="utf-8"))
    assert sorted(cache["places"]) == ["carrer del historiador chabas 5, valencia", "teatre talia, valencia"] and cache["version"] == 1
    # The next run places the same records from the cache and asks nobody.
    calls.clear()
    later = _etl()
    later.load(later.transform(later.extract()))
    assert calls == [] and {event["title"]: (event["lat"], event["metadata"].get("geo_basis")) for event in _stored(later)}["Obra A"] == (39.4812, "venue")


def test_the_registered_script_writes_the_file_the_tab_and_the_api_read(monkeypatch, tmp_path: Path):
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]))
    _etl().run()
    stored = json.loads((tmp_path / "data" / "valencia_events" / "valencia_events.json").read_text(encoding="utf-8"))
    assert [event["title"] for event in stored] == ["Concierto"]


def test_the_first_detection_survives_the_next_run(monkeypatch):
    kept, gone, later = _raw("Se queda", "2026-12-10", "ok"), _raw("Desaparece", "2026-12-11", "ok"), _raw("Nuevo", "2026-12-12", "ok")
    first_run = _etl()
    _use(monkeypatch, _source("ok", [kept, gone]))
    first_run.load(first_run.transform(first_run.extract()))
    ids = {event["title"]: event["event_id"] for event in _stored(first_run)}
    assert {event["title"]: event["first_detected_at"] for event in _stored(first_run)} == {"Se queda": T1_ISO, "Desaparece": T1_ISO}

    monkeypatch.setattr(composer, "madrid_now", lambda: T2)
    second_run = _etl()
    _use(monkeypatch, _source("ok", [kept, later]))
    second_run.load(second_run.transform(second_run.extract()))
    stored = {event["title"]: event for event in _stored(second_run)}

    assert list(stored) == ["Se queda", "Nuevo"]  # an event the source no longer lists is gone
    assert (stored["Se queda"]["first_detected_at"], stored["Se queda"]["first_detected_local"], stored["Se queda"]["last_seen_at"]) == (T1_ISO, "sáb 28/11/2026 · 06:00", T2_ISO)
    assert (stored["Nuevo"]["first_detected_at"], stored["Nuevo"]["last_seen_at"]) == (T2_ISO, T2_ISO)
    assert stored["Se queda"]["event_id"] == ids["Se queda"]
    stamps = json.loads((second_run.output_dir / STAMPS_FILE).read_text(encoding="utf-8"))["events"]
    assert stamps[ids["Desaparece"]]["first_detected_at"] == T1_ISO  # remembered for a while: it may come back
    assert stamps[ids["Se queda"]] == {"first_detected_at": T1_ISO, "last_seen_at": T2_ISO}


def test_an_event_that_comes_back_keeps_its_first_detection(monkeypatch):
    """It left the listing and returned: it is the same event, so its first detection does not move."""
    back = _raw("Vuelve", "2026-12-10", "ok")
    for listed, now in (([back], T1), ([_raw("Otra", "2026-12-11", "ok")], T1), ([back], T2)):
        monkeypatch.setattr(composer, "madrid_now", lambda now=now: now)
        _use(monkeypatch, _source("ok", listed))
        run = _etl()
        run.load(run.transform(run.extract()))
    stored = {event["title"]: event for event in _stored(run)}
    assert list(stored) == ["Vuelve"]
    assert (stored["Vuelve"]["first_detected_at"], stored["Vuelve"]["last_seen_at"]) == (T1_ISO, T2_ISO)


def _what_the_decoder_says(text: str) -> str:
    """What the decoder of JSON says of ``text``, which is not JSON: a local message, the one the line quotes."""
    with pytest.raises(json.JSONDecodeError) as refused:
        json.loads(text)
    return str(refused.value)


def test_a_run_over_a_state_file_that_cannot_be_read_ends_with_error_and_writes_nothing(monkeypatch, caplog):
    """T-496. The state file is the only place that holds when each event was first detected: a run that went on stamped every event with the moment of the run. Until 2026-12-09 a file that could not be read meant nothing was known yet, with no line, and the run wrote the file again."""
    etl = _etl()
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]))
    etl.load(etl.transform(etl.extract()))  # a good run: the events, the state file, the status of the sources
    watched = (EVENTS_FILE, SOURCE_STATUS_FILE, PAGE_CACHE_FILE, GEOCODE_CACHE_FILE)

    def as_stored() -> dict:
        return {name: ((etl.output_dir / name).read_bytes() if (etl.output_dir / name).exists() else None) for name in watched}

    kept = as_stored()
    stamps_file = etl.output_dir / STAMPS_FILE
    whole = stamps_file.read_bytes().replace(b"\r\n", b"\n")  # one byte per line end, whatever this platform wrote
    cut = whole[: whole.index(b'"events"')]  # cut where a run died while writing: not JSON
    monkeypatch.setattr(composer, "madrid_now", lambda: T2)  # a run that went on would stamp every event with T2

    for held, says in ((cut, f"JSONDecodeError: {_what_the_decoder_says(cut.decode('utf-8'))}"), (b"[]", "ValueError: the file holds no state file of stamps")):
        stamps_file.write_bytes(held)
        later = _etl()
        caplog.set_level(logging.ERROR, logger=later.logger.name)
        caplog.clear()
        with pytest.raises(ETLError) as caught:
            later.transform(later.extract())
        reason = f"The file of the run before could not be read whole ({says}): the run ends here and leaves the file as it is"
        assert error_text(caught.value) == f"ETLError: {reason}" and caught.value.context == {"etl_name": "valencia_events", "phase": "transform"}
        assert [(record.getMessage(), record.exc_info) for record in caplog.records if record.name == later.logger.name and record.levelno == logging.ERROR] == [(reason, None)]
        assert stamps_file.read_bytes() == held  # left as it was, damaged
        assert as_stored() == kept


def test_nothing_to_load_keeps_the_last_good_file(monkeypatch):
    etl = _etl()
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]))
    etl.load(etl.transform(etl.extract()))
    before = (etl.output_dir / EVENTS_FILE).read_bytes()

    etl.load([])
    assert (etl.output_dir / EVENTS_FILE).read_bytes() == before


# --- the page of an event (T-265) ---------------------------------------------------------------------

MONTHLY = "visitvalencia.com/agenda-mensual"
FIXTURES = Path(__file__).parent / "fixtures" / "valencia_events"
BUNBURY = "https://www.visitvalencia.com/agenda-valencia/concierto-de-bunbury-en-valencia"
ETNO = "https://www.visitvalencia.com/agenda-valencia/disfruta-de-la-programacion-de-otono-e-invierno-de-letno"


def _pages(monkeypatch, bodies: dict[str, bytes | Exception]) -> list[str]:
    """Replace the page reader's HTTP by ``bodies``, by URL; pages do not wait. Returns the URLs asked."""
    calls: list[str] = []

    def fetch(url, **kwargs):
        calls.append(url)
        answer = bodies[url]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(pages, "fetch_page", fetch)
    monkeypatch.setattr(pages, "pause", lambda: None)
    return calls


def _no_nominatim(monkeypatch) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr(geocode, "_get", lambda url, **kwargs: asked.append(kwargs["params"]["q"]) or _Answer())
    return asked


def test_an_event_without_a_place_takes_it_from_its_page_without_asking_nominatim(monkeypatch, caplog):
    """The pin of the page places the event; its venue and address complete the record; one request for both sessions."""
    caplog.set_level(logging.INFO)
    calls = _pages(monkeypatch, {BUNBURY: (FIXTURES / "visitvalencia_event_page.html").read_bytes()})
    asked = _no_nominatim(monkeypatch)
    _use(monkeypatch, _source(MONTHLY, [_raw("Concierto de Bunbury en València", "2026-12-07", MONTHLY, BUNBURY), _raw("Otra sesión", "2026-12-08", MONTHLY, BUNBURY)]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    by_title = {event["title"]: event for event in _stored(etl)}
    bunbury = by_title["Concierto de Bunbury en València"]
    assert (bunbury["venue"], bunbury["address"], bunbury["zone"]) == ("Roig Arena", "C/ Bomber Ramón Duart, 12, València", "Quatre Carreres")
    assert (bunbury["lat"], bunbury["lon"], bunbury["metadata"]["geo_basis"]) == (39.449086, -0.364269, "page")
    assert (bunbury["metadata"]["venue_basis"], bunbury["metadata"]["address_basis"]) == ("page", "page")
    assert (by_title["Otra sesión"]["lat"], by_title["Otra sesión"]["lon"]) == (39.449086, -0.364269)  # the other session of the same page
    assert calls == [BUNBURY] and asked == []
    assert "Read 1 event page(s): 1 gave a place, 0 named none; 1 page(s) in the cache" in caplog.text
    assert list(json.loads((etl.output_dir / PAGE_CACHE_FILE).read_text(encoding="utf-8"))["pages"]) == [pages.canonical_url(BUNBURY)]

    later = _etl()  # the next run asks nobody: the page is remembered
    later.load(later.transform(later.extract()))
    assert calls == [BUNBURY] and asked == []
    assert {event["title"]: (event["lat"], event["metadata"].get("geo_basis")) for event in _stored(later)}["Concierto de Bunbury en València"] == (39.449086, "page")


def test_a_page_without_a_pin_leaves_the_placing_to_the_geocoder(monkeypatch):
    """No pin: the address the page gives is what Nominatim is asked for, once, and the centroid of the zone answers when it places nothing."""
    _pages(monkeypatch, {ETNO: (FIXTURES / "visitvalencia_event_page_no_pin.html").read_bytes()})
    asked = _no_nominatim(monkeypatch)
    _use(monkeypatch, _source(MONTHLY, [_raw("Disfruta de la programación de otoño e invierno de L’ETNO", "2026-12-02", MONTHLY, ETNO, end_date=date(2026, 12, 30))]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    (event,) = _stored(etl)
    assert (event["address"], event["venue"], event["zone"]) == ("Calle Corona, 36. 46003 València", "", "Ciutat Vella")  # the street is in the table of zones
    assert (event["category"], event["metadata"]["category_basis"]) == ("arte", "page")  # T-262: the title says nothing, the page files it under "exposición"
    assert asked == ["Calle Corona, 36. 46003 València"] * 2  # the address, once more on an empty answer, as for any place
    assert (event["lat"], event["lon"], event["metadata"]["geo_basis"]) == (*ZONE_CENTROIDS["Ciutat Vella"], "zone")


def test_a_run_reads_a_limited_number_of_pages_and_the_rest_in_the_next_run(monkeypatch):
    body = (FIXTURES / "visitvalencia_event_page.html").read_bytes()
    calls = _pages(monkeypatch, {BUNBURY: body, ETNO: body})
    _no_nominatim(monkeypatch)
    _use(monkeypatch, _source(MONTHLY, [_raw("Uno", "2026-12-07", MONTHLY, BUNBURY), _raw("Dos", "2026-12-08", MONTHLY, ETNO)]))
    monkeypatch.setattr(composer, "PAGES_PER_RUN", 1)

    first = _etl()
    first.load(first.transform(first.extract()))
    assert len(calls) == 1 and len(json.loads((first.output_dir / PAGE_CACHE_FILE).read_text(encoding="utf-8"))["pages"]) == 1
    second = _etl()
    second.load(second.transform(second.extract()))
    assert len(calls) == 2
    assert {event["title"]: event["metadata"].get("geo_basis") for event in _stored(second)} == {"Uno": "page", "Dos": "page"}


def test_a_refused_event_page_does_not_fail_the_run_and_teaches_nothing(monkeypatch, caplog):
    caplog.set_level(logging.WARNING)
    calls = _pages(monkeypatch, {BUNBURY: http.SourceBlockedError(BUNBURY, 429, "3600")})
    asked = _no_nominatim(monkeypatch)
    _use(monkeypatch, _source(MONTHLY, [_raw("Concierto", "2026-12-07", MONTHLY, BUNBURY)]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))  # the run completes

    (event,) = _stored(etl)
    assert (event["venue"], event["lat"], event["lon"]) == ("", None, None)
    assert calls == [BUNBURY] and asked == []
    assert not (etl.output_dir / PAGE_CACHE_FILE).exists()
    assert "visitvalencia.com answered HTTP 429 (Retry-After: 3600) for an event page" in caplog.text


def test_the_pages_of_the_other_sources_are_never_read(monkeypatch):
    """Only the agendas that have event pages are read: Visit València and the Ayuntamiento."""
    calls = _pages(monkeypatch, {})
    _no_nominatim(monkeypatch)
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-07", "ok", BUNBURY), _raw("Otro", "2026-12-07", "ok")]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))
    assert calls == [] and not (etl.output_dir / PAGE_CACHE_FILE).exists()


def test_an_event_of_the_ayuntamiento_takes_the_venue_of_its_page_and_is_placed_by_its_complex(monkeypatch):
    """The agenda of the Ayuntamiento names no venue; its event page does ("LUGAR: Sala Iturbi"), a hall the geocoder knows by its complex."""
    bsmv = "https://www.valencia.es/cas/agenda-de-la-ciudad/-/content/concierto-de-la-bsmv-ciclo-de-organo"
    calls = _pages(monkeypatch, {bsmv: (FIXTURES / "ayuntamiento_event_page.html").read_bytes()})
    asked = _no_nominatim(monkeypatch)
    _use(monkeypatch, _source("valencia.es", [_raw("Concierto de la BSMV - 'Ciclo de órgano'", "2026-12-03", "valencia.es", bsmv)]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    (event,) = _stored(etl)
    assert (event["venue"], event["zone"], event["metadata"]["venue_basis"]) == ("Sala Iturbi", "El Pla del Real", "page")
    assert asked == ["Palau de la Música, València"] * 2 + ["Palau de la Música"] * 2  # by the complex the hall is in; an empty answer is asked once more, then the form without the city
    assert calls == [bsmv] and (event["lat"], event["lon"]) == (ZONE_CENTROIDS["El Pla del Real"][0], ZONE_CENTROIDS["El Pla del Real"][1])  # nothing placed it: the centre of its zone


def test_the_area_of_the_page_gives_a_zone_when_it_names_one_of_them(monkeypatch):
    """Nothing in the tables places the event and the page has a pin: the «Zona» of the page is its zone when the area is one zone ("Centro histórico"), never when it spans several."""
    template = (FIXTURES / "visitvalencia_event_page_no_pin.html").read_text(encoding="utf-8")
    pin = '<script type="application/json" data-drupal-selector="drupal-settings-json">{"vv_components":{"simple_markers":[{"lat":39.4779,"lng":-0.3762}]}}</script>'
    historic = template.replace("Calle Corona, 36. 46003 València.", "Carrer del Bandoler, 3. 46001 València.").replace("</body>", pin + "</body>")
    arts = historic.replace("Centro histórico", "Ciudad de las Artes y Alameda")
    _pages(monkeypatch, {ETNO: historic.encode(), BUNBURY: arts.encode()})
    _no_nominatim(monkeypatch)
    _use(monkeypatch, _source(MONTHLY, [_raw("Ruta por el centro", "2026-12-07", MONTHLY, ETNO), _raw("Ruta por las artes", "2026-12-08", MONTHLY, BUNBURY)]))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    stored = {event["title"]: (event["zone"], event["metadata"].get("zone_basis"), event["metadata"]["geo_basis"]) for event in _stored(etl)}
    assert stored["Ruta por el centro"] == ("Ciutat Vella", "page", "page")
    assert stored["Ruta por las artes"] == ("", None, "page")  # the area covers Quatre Carreres and El Pla del Real: the event keeps "Sin zona"


def test_the_events_of_the_upv_are_placed_by_the_campus_of_their_hall_and_their_page_is_never_read(monkeypatch):
    """T-264: the hall of the feed ("Casa del Estudiante") is asked by the campus Nominatim knows, once for both; calum.upv.es is no host whose pages are read."""
    calls = _pages(monkeypatch, {})
    campus = {"lat": "39.4808517", "lon": "-0.3420311", "display_name": "Universitat Politècnica de València, la Carrasca, Algirós, València", "category": "amenity", "type": "university", "address": {"city": "Valencia"}}
    asked: list[str] = []

    def fake_get(url, **kwargs):
        asked.append(kwargs["params"]["q"])
        return _Answer([campus] if asked[-1] == "Universitat Politècnica de València, València" else [])

    monkeypatch.setattr(geocode, "_get", fake_get)
    records = upv.parse((FIXTURES / "upv_culture.xml").read_bytes())
    _use(monkeypatch, Source(upv.SOURCE, upv.LABEL, (upv.FEED_URL,), lambda logger=None: records))
    etl = _etl()
    etl.load(etl.transform(etl.extract()))

    by_title = {event["title"]: event for event in _stored(etl)}
    span, day = by_title["Brilla con fuerza para el día luz de la Voyager"], by_title["Entrega de Premios XXI Concurso Creación Artística"]
    assert len(by_title) == 2 and calls == []  # "Cultura Coreana" is an article; no page of calum.upv.es is read
    assert asked == ["Universitat Politècnica de València, València"]  # the hall by its campus, once for both events
    for event in (span, day):
        assert (event["source"], event["metadata"]["source_label"], event["venue"], event["zone"], event["lat"], event["lon"], event["metadata"]["geo_basis"]) == (upv.SOURCE, upv.LABEL, "Casa del Estudiante", "Algirós", 39.4808517, -0.3420311, "venue")
    assert (span["start_at"], span["end_at"], span["all_day"]) == ("2026-11-16T00:00:00+01:00", "2026-11-19T00:00:00+01:00", True)
    assert (day["start_at"], day["all_day"]) == ("2026-11-09T17:31:00+01:00", False)
    assert (span["category"], day["category"]) == ("arte", "arte")  # the span by the theme of the feed; the award by a word of its body ("vicerrectora de Arte")


# --- a source that goes silent -----------------------------------------------------------------------


def test_a_silent_source_keeps_its_events_that_have_not_ended(monkeypatch, caplog):
    future = _raw("Futura", "2026-12-20", "a", venue="La Rambleta")
    ongoing = _raw("En curso", "2026-11-20", "a", end_date=date(2026, 12, 5))
    over = _raw("Ya terminó", "2026-11-10", "a", end_date=date(2026, 11, 25))
    elsewhere = _raw("Otra fuente", "2026-12-01", "b")
    _use(monkeypatch, _source("a", [future, ongoing, over]), _source("b", [elsewhere]))
    first_run = _etl()
    first_run.load(first_run.transform(first_run.extract()))
    assert len(_stored(first_run)) == 4

    monkeypatch.setattr(composer, "madrid_now", lambda: T2)
    _silent_a(monkeypatch, elsewhere)
    second_run = _etl()
    second_run.load(second_run.transform(second_run.extract()))
    stored = {event["title"]: event for event in _stored(second_run)}

    assert sorted(stored) == ["En curso", "Futura", "Otra fuente"]  # "Ya terminó" is over: nothing to keep
    for title in ("Futura", "En curso"):
        assert stored[title]["metadata"]["carried_over"] is True
        assert (stored[title]["last_seen_at"], stored[title]["first_detected_at"]) == (T1_ISO, T1_ISO)  # the last run that really saw it
    assert stored["Futura"]["venue"] == "La Rambleta"
    assert "Carried over 2 stored events of the sources that gave nothing: a" in caplog.text
    assert (stored["Otra fuente"]["last_seen_at"], "carried_over" in stored["Otra fuente"]["metadata"]) == (T2_ISO, False)
    status = json.loads((second_run.output_dir / SOURCE_STATUS_FILE).read_text(encoding="utf-8"))
    assert [(entry["status"], entry["read"], entry["events"]) for entry in status["sources"]] == [("failed", 0, 2), ("ok", 1, 1)]


def test_a_stored_event_whose_last_sighting_lost_its_zone_is_still_carried(monkeypatch):
    """The file is written with the offset of Madrid; a hand can lose it. The event is still carried over a silent source, counted from that instant (T-485)."""
    _use(monkeypatch, _source("a", [_raw("Futura", "2026-12-20", "a")]), _source("b", [_raw("Otra", "2026-12-01", "b")]))
    first = _etl()
    first.load(first.transform(first.extract()))
    events_file = first.output_dir / EVENTS_FILE
    stored = json.loads(events_file.read_text(encoding="utf-8"))
    for event in stored:  # the clock of that run in UTC, as a file of before the zone was written next to a stamp says it
        event["last_seen_at"] = "2026-11-28T05:00:00"
    write_text_atomic(events_file, json.dumps(stored))

    monkeypatch.setattr(composer, "madrid_now", lambda: T2)
    _silent_a(monkeypatch, _raw("Otra", "2026-12-01", "b"))
    second = _etl()
    second.load(second.transform(second.extract()))
    carried = {event["title"]: event for event in _stored(second)}

    assert sorted(carried) == ["Futura", "Otra"]
    assert carried["Futura"]["metadata"]["carried_over"] is True
    assert carried["Futura"]["last_seen_at"] == "2026-11-28T05:00:00"  # kept as the file said it


def test_a_source_that_answers_drops_what_it_no_longer_lists(monkeypatch):
    """Only a silent source keeps its old events: a source that answers and drops an event means it."""
    _use(monkeypatch, _source("a", [_raw("Queda", "2026-12-20", "a"), _raw("Sale", "2026-12-21", "a")]), _source("b", [_raw("Otra", "2026-12-01", "b")]))
    _etl().load(_etl().transform(_etl().extract()))

    monkeypatch.setattr(composer, "madrid_now", lambda: T2)
    _use(monkeypatch, _source("a", [_raw("Queda", "2026-12-20", "a")]), _source("b", [_raw("Otra", "2026-12-01", "b")]))
    second = _etl()
    second.load(second.transform(second.extract()))
    assert sorted(_titles(second)) == ["Otra", "Queda"]  # what it no longer lists is gone
    assert not any(event["metadata"].get("carried_over") for event in _stored(second))


def test_carried_events_go_a_week_after_the_last_run_that_saw_them(monkeypatch):
    future = _raw("Futura", "2027-01-20", "a")
    other = _raw("Otra", "2026-12-01", "b")
    _use(monkeypatch, _source("a", [future]), _source("b", [other]))
    first = _etl()
    first.load(first.transform(first.extract()))

    for days in (CARRY_OVER_DAYS - 1, CARRY_OVER_DAYS, CARRY_OVER_DAYS + 1):
        monkeypatch.setattr(composer, "madrid_now", lambda days=days: T1 + timedelta(days=days))
        _silent_a(monkeypatch, other)
        run = _etl()
        run.load(run.transform(run.extract()))
        titles = _titles(run)
        assert ("Futura" in titles) is (days <= CARRY_OVER_DAYS), f"on day {days}: {titles}"


def test_the_days_are_counted_from_the_last_run_that_really_saw_the_event(monkeypatch):
    """A carried event is not "seen" by the runs that repeat it: it is dropped a week after the source went silent."""
    _use(monkeypatch, _source("a", [_raw("Futura", "2027-01-20", "a")]))
    first = _etl()
    first.load(first.transform(first.extract()))
    for days in (2, 4, 6):
        monkeypatch.setattr(composer, "madrid_now", lambda days=days: T1 + timedelta(days=days))
        _silent_a(monkeypatch, _raw("Otra", f"2026-12-{days:02d}", "b"))
        run = _etl()
        run.load(run.transform(run.extract()))
        stored = {event["title"]: event for event in _stored(run)}
        assert stored["Futura"]["metadata"]["carried_over"] is True
        assert stored["Futura"]["last_seen_at"] == T1_ISO  # never moved by the runs that repeat it

    monkeypatch.setattr(composer, "madrid_now", lambda: T1 + timedelta(days=8))
    _silent_a(monkeypatch, _raw("Otra", "2026-12-10", "b"))
    run = _etl()
    run.load(run.transform(run.extract()))
    assert _titles(run) == ["Otra"]


def test_a_carried_event_is_not_kept_twice_when_two_silent_sources_listed_it(monkeypatch):
    page = "https://www.example.invalid/mismo"
    _use(monkeypatch, _source("a", [_raw("Mismo", "2026-12-20", "a", url=page)]), _source("b", [_raw("Mismo", "2026-12-20", "b", url=page)]))
    first = _etl()
    first.load(first.transform(first.extract()))
    assert _titles(first) == ["Mismo"]  # both sources described one event: one record

    monkeypatch.setattr(composer, "madrid_now", lambda: T2)
    _use(monkeypatch, _source("a", error=TimeoutError("no answer")), _source("b", error=TimeoutError("no answer")), _source("c", [_raw("Otra", "2026-12-01", "c")]))
    second = _etl()
    second.load(second.transform(second.extract()))
    assert sorted(_titles(second)) == ["Mismo", "Otra"]  # still one record, not one per silent source


def test_an_undated_event_of_a_silent_source_is_not_carried(monkeypatch):
    """Without a date nothing tells whether it is still on: it goes with the listing that printed it."""
    _use(monkeypatch, _source("a", [_raw("Sin fecha", "", "a"), _raw("Con fecha", "2027-01-20", "a")]), _source("b", [_raw("Otra", "2026-12-01", "b")]))
    _etl().load(_etl().transform(_etl().extract()))
    _silent_a(monkeypatch, _raw("Otra", "2026-12-01", "b"))
    run = _etl()
    run.load(run.transform(run.extract()))
    assert sorted(_titles(run)) == ["Con fecha", "Otra"]


def test_a_stored_event_that_this_run_lists_again_is_not_repeated(monkeypatch):
    """Another source lists the event the silent source used to list: one record, and it is not flagged."""
    _use(monkeypatch, _source("a", [_raw("Futura", "2026-12-20", "a")]), _source("b", [_raw("Otra", "2026-12-01", "b")]))
    _etl().load(_etl().transform(_etl().extract()))
    _silent_a(monkeypatch, _raw("Otra", "2026-12-01", "b"), _raw("Futura", "2026-12-20", "b"))
    run = _etl()
    run.load(run.transform(run.extract()))
    stored = {event["title"]: event for event in _stored(run)}
    assert sorted(stored) == ["Futura", "Otra"]
    assert not stored["Futura"]["metadata"].get("carried_over")
    assert stored["Futura"]["last_seen_at"] == T1_ISO


def test_the_stored_events_of_a_file_that_cannot_be_read_end_the_reading_with_an_error(monkeypatch, tmp_path: Path):
    """T-496. Until 2026-12-09 the stored events of a file that could not be read were simply none, with no line: the events of a source that gave nothing were dropped from the file at the next load, and the run ended well. The reading ends with ``ETLError`` before anything is written, and the file stays as it was. Each way a file cannot be read whole is proven once for every ETL in ``Tests/etl/test_unreadable_previous_file.py``."""
    etl = _etl()
    assert etl._previous_events() == []  # no file yet
    for held in ("{not json", json.dumps({"not": "a list"}), json.dumps([{"title": "una"}, "basura", 3])):
        write_text_atomic(etl.output_dir / EVENTS_FILE, held)
        with pytest.raises(ETLError) as caught:
            etl._previous_events()
        said = error_text(caught.value)
        assert said.startswith("ETLError: The file of the run before could not be read whole (") and said.endswith(": the run ends here and leaves the file as it is")
        assert (etl.output_dir / EVENTS_FILE).read_text(encoding="utf-8") == held


# --- The lines of the module name the type of an error, never its message (T-397) ---


def test_the_line_of_an_event_that_cannot_be_processed_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The event is left out, as before. The line interpolated the error."""
    def lost(value: Any) -> str:
        raise ValueError(MARK)

    monkeypatch.setattr(composer, "_to_iso_date", lost)
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.process_valencia_events([_raw("Concierto", "2026-12-10", "ok")]) == []

    assert [(record.getMessage(), record.exc_info) for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.ERROR] == [("Error processing event: ValueError", None)]


def test_the_line_of_a_record_that_cannot_be_normalised_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The event is left out, as before, and the run goes on. The line interpolated the error."""
    def lost(*args: Any, **kwargs: Any) -> dict:
        raise ValueError(MARK)

    monkeypatch.setattr(composer, "normalise_record", lost)
    monkeypatch.setattr(pages, "fetch_page", lost)  # the record asks no page here: this must not be reached
    _use(monkeypatch, _source("ok", [_raw("Concierto", "2026-12-10", "ok")]))
    etl = _etl()
    caplog.set_level(logging.ERROR, logger=etl.logger.name)

    assert etl.transform(etl.extract()) == []

    assert [(record.getMessage(), record.exc_info) for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.ERROR] == [("Failed to create model for event: ValueError", None)]


def test_the_line_of_a_run_that_fails_names_the_type_of_the_error_and_never_its_message(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The run still ends with the error, uncaught: the log of the script in the orchestrator keeps its traceback. The line of the wrapper printed one too."""
    class Broken:
        """An ETL whose run fails: the line of the wrapper is what matters here, not the pipeline."""

        logger = logging.getLogger("valencia_events.test.wrapper")

        def run(self) -> Any:
            raise OSError(f"[Errno 28] No space left on device: {MARK}")

    monkeypatch.setattr(composer, "ValenciaEventsETL", Broken)
    caplog.set_level(logging.ERROR, logger=Broken.logger.name)

    with pytest.raises(OSError):
        composer.main()

    assert [(record.getMessage(), record.exc_info) for record in caplog.records if record.name == Broken.logger.name] == [("ETL failed: OSError", None)]
