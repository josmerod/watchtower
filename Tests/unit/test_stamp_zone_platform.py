"""Readers of the platform measured with stamps of both kinds (T-409, the fifth family).

``api/public.py``, ``alerts/rules_store.py``, ``repositories/base_repository.py`` and the readers of the two models
have no line to change: the guard of the stamps finds nothing in them, and each reader either reads no stamp at all,
or reads one value at a time into an aware instant whatever way the stamp says it. ``data_quality/deduplication.py``
and the Metrics tab are measured in their own test files. The search index and the radar read no stamp into a
``datetime``: an item takes an epoch from ``sortable_date()``, so a file may mix the ways of saying an instant.

Since T-428 the readers that read a stamp of ours go through ``read_stamp()``: the one date reader of the tabs, the
Benchmarks tab and the tab of prices. The security tab and the aids tab read the date of a source and stay as they are.

Each test drives a reader with one instant said the ways a file says it (with ``+00:00``, with ``Z``, without its
zone, and in another zone where the reader is one of T-428), under the clock of Madrid and under the clock of UTC
where the reader has one, so that a change that breaks one of the ways, or one of the two clocks, fails here.
Fixtures only: nothing under ``data/`` is read, and no request leaves this file (the addresses of the fixtures are
https://example.invalid/…).
"""

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from src.alerts import rules_store
from src.services.content_search import build_index
from src.web.dashboard.components import benchmarks_tab, price_watch_tab, security_tab, spanish_public_aid_tab, tech_radar_tab
from src.web.dashboard import utils as dashboard_utils
from Tests.etl.clocks import madrid_clock, utc_clock

MOMENT = datetime(2026, 11, 28, 12, 20)  # the wall clock of UTC, naive: what utc_now() gives
WAY_SUFFIX = {"with +00:00": "+00:00", "without a zone": "", "with Z": "Z"}
WAY_IDS = list(WAY_SUFFIX)
CLOCKS = {"Madrid's clock": madrid_clock, "UTC's clock": utc_clock}
ANOTHER_ZONE = "with +02:00"  # the same instant in a zone two hours ahead of UTC
ALL_WAYS = [*WAY_IDS, ANOTHER_ZONE]


def said(moment: datetime, way: str) -> str:
    """The instant ``moment`` as a file says it, in one of the three ways: its wall clock in UTC, with the way's suffix."""
    return moment.replace(tzinfo=None).isoformat(timespec="seconds") + WAY_SUFFIX[way]


def stamped(moment: datetime, way: str) -> str:
    """The instant ``moment`` as a file says it: one of the three ways, or ``ANOTHER_ZONE``, whose wall clock is two hours ahead."""
    if way == ANOTHER_ZONE:
        return (moment + timedelta(hours=2)).isoformat(timespec="seconds") + "+02:00"
    return said(moment, way)


def _texts(component: Any) -> list[str]:
    """Every string under a component of Dash, in the order of the page."""
    if isinstance(component, str):
        return [component]
    if isinstance(component, dict):
        return [text for value in component.values() for text in _texts(value)]
    if isinstance(component, (list, tuple)):
        return [text for value in component for text in _texts(value)]
    children = getattr(component, "children", None)
    return _texts(children) if children is not None else []


# --- The one date reader of the tabs: web/dashboard/utils.py, through read_stamp() since T-428; :137 and :147 read a source ---


@pytest.mark.parametrize("way", WAY_IDS)
@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_one_date_reader_of_the_tabs_answers_one_instant_whatever_the_clock(way: str, clock: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """``parse_date_universal`` names the zone before it converts: every tab that parses a date goes through it."""
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(said(MOMENT, way)) == MOMENT.replace(tzinfo=UTC)


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_a_unix_time_read_by_the_tabs_is_the_epoch_of_utc_whatever_the_clock(clock: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """``web/dashboard/utils.py:152``: the epoch is read with its zone named."""
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(str(int(MOMENT.replace(tzinfo=UTC).timestamp()))) == MOMENT.replace(tzinfo=UTC)


def test_the_one_date_reader_of_the_tabs_reads_a_stamp_of_another_offset_as_the_instant_it_names() -> None:
    """``2026-11-28T14:20:00+02:00`` is 12:20 in UTC: the reader converts instead of keeping the wall clock of the stamp (T-428)."""
    assert dashboard_utils.parse_date_universal("2026-11-28T14:20:00+02:00") == MOMENT.replace(tzinfo=UTC)


def test_the_one_date_reader_of_the_tabs_holds_stamps_of_both_kinds_side_by_side() -> None:
    """The three ways in one list, sorted: every one comes out aware, so the sort raises nothing and orders by the instants."""
    older = MOMENT - timedelta(hours=25)

    parsed = sorted(dashboard_utils.parse_date_universal(text) for text in (said(MOMENT, "without a zone"), said(older, "with +00:00"), "2026-11-28T14:20:00+02:00"))

    assert parsed == [older.replace(tzinfo=UTC), MOMENT.replace(tzinfo=UTC), MOMENT.replace(tzinfo=UTC)]


# The formats of the sources that ISO refuses (``30/11/2026``), and what each names: the wall clock it prints when the format
# has no zone, read as UTC; the instant it names when it has an offset. ``web/dashboard/utils.py:142`` tries them after
# ``read_stamp()`` raised (T-428).
SOURCE_FORMATS = [
    ("30/11/2026", datetime(2026, 11, 30)),
    ("Nov 30, 2026", datetime(2026, 11, 30)),
    ("6.14.25", datetime(2025, 6, 14)),  # a year on two digits, as the format reads it
    ("Mon, 30 Nov 2026 10:20:30 +0100", datetime(2026, 11, 30, 9, 20, 30)),
]


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
@pytest.mark.parametrize(("text", "instant"), SOURCE_FORMATS, ids=[text for text, _ in SOURCE_FORMATS])
def test_the_one_date_reader_of_the_tabs_reads_the_formats_of_the_sources_in_utc(monkeypatch: pytest.MonkeyPatch, clock: str, text: str, instant: datetime) -> None:
    """T-428: ``web/dashboard/utils.py:142`` reads the formats of the sources, and stays as it is: none of them is a stamp of ours.

    A format without a zone is read as UTC, never on the clock of the process; one with an offset is the instant it names.
    """
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(text) == instant.replace(tzinfo=UTC)


# A date with slashes and four digits is read day-first since T-457: ``%d/%m/%Y`` is tried before ``%m/%d/%Y``. The only
# files of production that hold such a date are the events of València, which write the day first. The American format
# stays in the list after the day-first one, so a date that only it reads still reads.
DAY_FIRST = [
    ("01/02/2026", datetime(2026, 2, 1)),  # ambiguous until T-457: the first of February, not the second of January
    ("13/02/2026", datetime(2026, 2, 13)),  # can only be day-first: read as it was
    ("12/25/2026", datetime(2026, 12, 25)),  # can only be month-first: the American format stays in the list
]


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
@pytest.mark.parametrize(("text", "instant"), DAY_FIRST, ids=[text for text, _ in DAY_FIRST])
def test_a_date_with_slashes_and_four_digits_is_read_day_first(monkeypatch: pytest.MonkeyPatch, clock: str, text: str, instant: datetime) -> None:
    """T-457: ``web/dashboard/utils.py:142`` tries ``%d/%m/%Y`` before ``%m/%d/%Y``, whatever the clock of the process."""
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(text) == instant.replace(tzinfo=UTC)


def test_what_no_slashed_format_reads_falls_through_to_the_rest_of_the_list_as_before() -> None:
    """T-457 moves one format and no other: the rest of the list gets its turn as before, and the formats on two digits stay month-first."""
    unread = ["31/02/2026", "13/13/2026"]  # no 31st of February and no thirteenth month: neither order reads them

    assert [dashboard_utils.parse_date_universal(text) for text in unread] == [None, None]
    assert dashboard_utils.parse_date_universal("2026/12/01") == datetime(2026, 12, 1, tzinfo=UTC)  # the format that follows the slashed ones
    assert dashboard_utils.parse_date_universal("25 Dec 2026") == datetime(2026, 12, 25, tzinfo=UTC)
    assert dashboard_utils.parse_date_universal("6/14/25") == datetime(2025, 6, 14, tzinfo=UTC)  # the family of two digits
    assert dashboard_utils.parse_date_universal("01/02/26") == datetime(2026, 1, 2, tzinfo=UTC)


# --- The tabs that read a date one value at a time ---------------------------------------------------------------


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_security_tab_reads_the_date_of_an_entry_as_one_instant(way: str) -> None:
    """``security_tab.py:123/:127``: a date without its zone is UTC; the entry is then compared with the week before (``:135``)."""
    two_days_before = MOMENT.replace(tzinfo=UTC) - timedelta(days=2)

    parsed = security_tab._parse_date(said(two_days_before, way))

    assert parsed == two_days_before and parsed.utcoffset() == timedelta(0)


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_price_tab_says_when_the_prices_were_read_the_same(way: str) -> None:
    """``price_watch_tab.read_moment``: ``generated_at`` of the snapshot, read through ``read_stamp()`` and shown in UTC."""
    text = said(MOMENT, way)

    assert price_watch_tab.read_moment(text) == MOMENT.replace(tzinfo=UTC)
    assert price_watch_tab.footer_text({"generated_at": text}, []) == "Última lectura: 28 nov 2026 12:20 UTC · 0 productos · 0 plataformas"


def test_the_price_tab_reads_a_stamp_of_another_offset_at_its_instant() -> None:
    """``read_moment`` reads through ``read_stamp()`` and keeps its aware clock of UTC (T-428).

    It used to answer a stamp with another offset on the clock of the stamp, and the footer said ``14:20 UTC`` for the instant 12:20.
    """
    moment = price_watch_tab.read_moment(stamped(MOMENT, ANOTHER_ZONE))

    assert moment == MOMENT.replace(tzinfo=UTC) and moment.utcoffset() == timedelta(0)
    assert price_watch_tab.footer_text({"generated_at": stamped(MOMENT, ANOTHER_ZONE)}, []) == "Última lectura: 28 nov 2026 12:20 UTC · 0 productos · 0 plataformas"


def test_the_price_tab_reads_the_day_of_a_date_and_nothing_else() -> None:
    """T-428: ``short_day`` reads the first ten signs of a date as a day of the source, and stays so: no zone reaches it."""
    assert price_watch_tab.short_day("2026-11-28T12:20:00+00:00") == price_watch_tab.short_day("2026-11-28") == "28 nov"
    assert price_watch_tab.short_day("28/11/2026") == "28/11/2026"


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_aids_tab_reads_the_day_of_a_record_the_same(way: str) -> None:
    """``spanish_public_aid_tab.py:183``: the day of a deadline, from a date or a stamp, in UTC."""
    assert spanish_public_aid_tab._parse_date(said(MOMENT, way)) == date(2026, 11, 28)
    assert spanish_public_aid_tab._parse_date("2026-11-28") == date(2026, 11, 28)


@pytest.mark.parametrize("way", ALL_WAYS)
def test_the_benchmarks_tab_says_when_it_was_read_in_utc_whatever_the_way(tmp_path, monkeypatch: pytest.MonkeyPatch, way: str) -> None:
    """``benchmarks_tab.py``: ``fetched_at`` of the file of a category, printed in UTC, the clock the ETL writes it with.

    A stamp with another offset names the same instant, and the tab used to print the wall clock of the stamp (``14:20``) where
    it prints the hour of UTC. The tab keeps no clock of its own: it reads through ``read_stamp()`` (T-428).
    """
    path = tmp_path / "bridgebench_security.json"
    path.write_text(json.dumps({"fetched_at": stamped(MOMENT, way), "models": [{"rank": 1, "model": "Un modelo", "score": 90.0}]}), encoding="utf-8")
    monkeypatch.setattr(benchmarks_tab, "_benchmark_file", lambda name: str(tmp_path / name))

    assert "Actualizado: 2026-11-28 12:20 · Modelos: 1" in _texts(benchmarks_tab._build_category_tab("security"))


# --- The rules of the alerts --------------------------------------------------------------------------------------


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_sentence_of_a_stale_source_names_utc_whatever_the_clock(monkeypatch: pytest.MonkeyPatch, clock: str) -> None:
    """``rules_store.py:213`` reads no stamp: it makes one from an epoch, aware, for the sentence of the rule."""
    evening = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(rules_store, "datetime", CLOCKS[clock](evening))

    rule = rules_store.build_freshness_rule({"key": "cursos", "label": "Cursos", "age_hours": 8, "status": "stale"}, now=evening.timestamp())

    assert rule["description"] == "Fuente Cursos sin datos desde 2026-12-06 10:00 UTC (8 h)"


# --- The search index and the radar: an epoch per item (services/content_search.py:153, :172, :189; tech_radar_tab.py:204, :275) -----
# The files whose stamps began to carry their zone under T-409 are read here: a channel of YouTube, the alphaXiv feed and the
# Ollama library of the radar. An item takes an epoch from sortable_date(), never a datetime, so a file may say one instant
# with its zone and the next without, and nothing meets a clock of the process.

INDEX_INSTANTS = [datetime(2026, 11, 28, 12, 20), datetime(2026, 11, 26, 23, 30), datetime(2026, 11, 25, 9, 0)]  # newest first
INDEX_EPOCHS = [instant.replace(tzinfo=UTC).timestamp() for instant in INDEX_INSTANTS]
OLLAMA = next(source for source in tech_radar_tab.RADAR_SOURCES if source["key"] == "ollama")


def _write(root, relative: str, rows: list[dict[str, Any]]) -> None:
    """Write ``rows`` as the JSON file ``relative`` under a temporary data root."""
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(rows), encoding="utf-8")


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_search_index_dates_and_orders_an_item_by_its_instant_whichever_way_it_is_said(tmp_path, way: str) -> None:
    """``services/content_search.py:146-189``: a paper, a video, a coin and a release without a date, each with its epoch."""
    stamps = [said(instant, way) for instant in INDEX_INSTANTS]
    _write(tmp_path, "arxiv/alphaxiv_trending_latest.json", [{"title": "Paper", "link": "https://example.invalid/paper", "published": stamps[0]}])
    _write(tmp_path, "youtube/Chan/youtube_videos.json", [{"title": "Video", "url": "https://example.invalid/video", "published_at": stamps[1]}])
    _write(tmp_path, "markets/coingecko_latest.json", [{"id": "coin", "name": "Coin", "symbol": "cnt", "fetched_at": stamps[2]}])
    _write(tmp_path, "github/stack_releases_latest.json", [{"title": "Release", "link": "https://example.invalid/release"}])

    items = build_index(tmp_path)

    assert {item["title"]: item["_epoch"] for item in items} == {"Paper": INDEX_EPOCHS[0], "Video": INDEX_EPOCHS[1], "Coin (CNT)": INDEX_EPOCHS[2], "Release": 0.0}
    assert [item["title"] for item in sorted(items, key=lambda item: item["_epoch"], reverse=True)] == ["Paper", "Video", "Coin (CNT)", "Release"]


@pytest.mark.parametrize("way", WAY_IDS)
@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_radar_orders_the_ollama_library_by_the_instants_whichever_way_each_is_said(monkeypatch: pytest.MonkeyPatch, way: str, clock: str) -> None:
    """``tech_radar_tab.py:204/:228/:275``: the library of Ollama, dated by ``published`` and else by ``fetched_at``, newest first."""
    monkeypatch.setattr(tech_radar_tab, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))
    stamps = [said(instant, way) for instant in INDEX_INSTANTS]
    rows = [
        {"title": "Model b", "link": "https://example.invalid/b", "published": stamps[1]},
        {"title": "Model a", "link": "https://example.invalid/a", "published": stamps[0]},
        {"title": "Model c", "link": "https://example.invalid/c", "fetched_at": stamps[2]},
    ]

    texts = _texts(tech_radar_tab._render_source_section(OLLAMA, all_data={OLLAMA["file"]: rows}))

    assert [text for text in texts if text.startswith("Model ") or text[:4] == "2026"] == ["Model a", "2026-11-28", "Model b", "2026-11-26", "Model c", "2026-11-25"]
