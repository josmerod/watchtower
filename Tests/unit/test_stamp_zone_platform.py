"""Readers of the platform measured with stamps of both kinds, and left as they are (T-409, the fifth family).

``api/public.py``, ``alerts/rules_store.py``, ``repositories/base_repository.py`` and the readers of the two models
have no line to change: the guard of the stamps finds nothing in them, and each reader either reads no stamp at all,
or reads one value at a time into an aware instant whatever way the stamp says it. ``data_quality/deduplication.py``
and the Metrics tab are measured in their own test files.

Each test drives a reader with one instant said the three ways a file says it (with ``+00:00``, with ``Z``, without its
zone), under the clock of Madrid and under the clock of UTC where the reader has one, so that a change that breaks one
of the three, or one of the two clocks, fails here. Fixtures only: nothing under ``data/`` is read, and no request
leaves this file (the addresses of the fixtures are https://example.invalid/…).
"""

import json
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from src.alerts import rules_store
from src.web.dashboard.components import benchmarks_tab, price_watch_tab, security_tab, spanish_public_aid_tab
from src.web.dashboard import utils as dashboard_utils
from Tests.etl.clocks import madrid_clock, utc_clock

MOMENT = datetime(2026, 11, 28, 12, 20)  # the wall clock of UTC, naive: what utc_now() gives
WAY_SUFFIX = {"with +00:00": "+00:00", "without a zone": "", "with Z": "Z"}
WAY_IDS = list(WAY_SUFFIX)
CLOCKS = {"Madrid's clock": madrid_clock, "UTC's clock": utc_clock}


def said(moment: datetime, way: str) -> str:
    """The instant ``moment`` as a file says it, in one of the three ways: its wall clock in UTC, with the way's suffix."""
    return moment.replace(tzinfo=None).isoformat(timespec="seconds") + WAY_SUFFIX[way]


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


# --- The one date reader of the tabs: web/dashboard/utils.py:93, :96, :137, :138, :147 ----------------------------------


@pytest.mark.parametrize("way", WAY_IDS)
@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_one_date_reader_of_the_tabs_answers_one_instant_whatever_the_clock(way: str, clock: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """``parse_date_universal`` names the zone before it converts: every tab that parses a date goes through it."""
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(said(MOMENT, way)) == MOMENT.replace(tzinfo=UTC)


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_a_unix_time_read_by_the_tabs_is_the_epoch_of_utc_whatever_the_clock(clock: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """``web/dashboard/utils.py:147``: the epoch is read with its zone named."""
    monkeypatch.setattr(dashboard_utils, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert dashboard_utils.parse_date_universal(str(int(MOMENT.replace(tzinfo=UTC).timestamp()))) == MOMENT.replace(tzinfo=UTC)


# --- The tabs that read a date one value at a time ---------------------------------------------------------------


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_security_tab_reads_the_date_of_an_entry_as_one_instant(way: str) -> None:
    """``security_tab.py:123/:127``: a date without its zone is UTC; the entry is then compared with the week before (``:135``)."""
    two_days_before = MOMENT.replace(tzinfo=UTC) - timedelta(days=2)

    parsed = security_tab._parse_date(said(two_days_before, way))

    assert parsed == two_days_before and parsed.utcoffset() == timedelta(0)


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_price_tab_says_when_the_prices_were_read_the_same(way: str) -> None:
    """``price_watch_tab.py:183/:186``: ``generated_at`` of the snapshot, read and shown in UTC."""
    text = said(MOMENT, way)

    assert price_watch_tab.read_moment(text) == MOMENT.replace(tzinfo=UTC)
    assert price_watch_tab.footer_text({"generated_at": text}, []) == "Última lectura: 28 nov 2026 12:20 UTC · 0 productos · 0 plataformas"


@pytest.mark.parametrize("way", WAY_IDS)
def test_the_aids_tab_reads_the_day_of_a_record_the_same(way: str) -> None:
    """``spanish_public_aid_tab.py:183``: the day of a deadline, from a date or a stamp, in UTC."""
    assert spanish_public_aid_tab._parse_date(said(MOMENT, way)) == date(2026, 11, 28)
    assert spanish_public_aid_tab._parse_date("2026-11-28") == date(2026, 11, 28)


@pytest.mark.parametrize("way", WAY_IDS)
@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_benchmarks_tab_says_when_it_was_read_the_same_whatever_the_clock(tmp_path, monkeypatch: pytest.MonkeyPatch, way: str, clock: str) -> None:
    """``benchmarks_tab.py:192``: ``fetched_at`` of the file of a category, printed on the clock it was written with (UTC)."""
    path = tmp_path / "bridgebench_security.json"
    path.write_text(json.dumps({"fetched_at": said(MOMENT, way), "models": [{"rank": 1, "model": "Un modelo", "score": 90.0}]}), encoding="utf-8")
    monkeypatch.setattr(benchmarks_tab, "_benchmark_file", lambda name: str(tmp_path / name))
    monkeypatch.setattr(benchmarks_tab, "datetime", CLOCKS[clock](MOMENT.replace(tzinfo=UTC)))

    assert "Actualizado: 2026-11-28 12:20 · Modelos: 1" in _texts(benchmarks_tab._build_category_tab("security"))


# --- The rules of the alerts --------------------------------------------------------------------------------------


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_the_sentence_of_a_stale_source_names_utc_whatever_the_clock(monkeypatch: pytest.MonkeyPatch, clock: str) -> None:
    """``rules_store.py:213`` reads no stamp: it makes one from an epoch, aware, for the sentence of the rule."""
    evening = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(rules_store, "datetime", CLOCKS[clock](evening))

    rule = rules_store.build_freshness_rule({"key": "cursos", "label": "Cursos", "age_hours": 8, "status": "stale"}, now=evening.timestamp())

    assert rule["description"] == "Fuente Cursos sin datos desde 2026-12-06 10:00 UTC (8 h)"
