"""Humble Bundle: the end date a listing states is written as ISO in UTC wherever the ETL runs (T-409).

The date is the source's: the listing page embeds one per bundle, and the ETL republishes it converted to UTC. One that names
no zone is UTC, as every date without a zone is in the files, and no longer the local time of the process. The pages are
strings built here in the page's shape: no browser is launched and no site is asked.

The two clocks cannot tell this defect apart. ``astimezone()`` of a date without a zone goes by the zone of the process,
not by the clock a module is given (a probe of T-409 showed it), so on a machine in Madrid the old line fails under both
clocks and on a machine in UTC under neither. The tests pin the date; where they were seen red is in the report.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from src.etl.games import games_get_humblebundles as etl
from Tests.etl.clocks import madrid_clock, utc_clock

FROZEN = datetime(2026, 12, 8, 17, 0, tzinfo=UTC)
CLOCKS = [madrid_clock, utc_clock]
CLOCK_IDS = ["under Madrid's clock", "under UTC's clock"]

# The end date as a listing could state it, and what the file carries: with a Z, with its zone, with an offset of its own,
# and without a zone, which is UTC.
STATED = [
    ("2026-12-15T18:00:00.000Z", "2026-12-15T18:00:00+00:00"),
    ("2026-12-15T18:00:00+00:00", "2026-12-15T18:00:00+00:00"),
    ("2026-12-15T10:00:00.000-08:00", "2026-12-15T18:00:00+00:00"),
    ("2026-12-15T18:00:00", "2026-12-15T18:00:00+00:00"),
]


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root is ``tmp_path``: a scraper built here makes its folder there, never under data/."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "ensure_directories", lambda dirs: [(tmp_path / name).mkdir(parents=True, exist_ok=True) for name in dirs])
    return tmp_path


def _frozen(monkeypatch: pytest.MonkeyPatch, clock) -> None:
    monkeypatch.setattr(etl, "datetime", clock(FROZEN))


def _bundle(slug: str, end_date) -> dict:
    """An object in the shape the page embeds, trimmed to what the ETL reads."""
    return {"category": "games", "endDate": end_date, "includedItemTitles": ["A Game"], "itemsCount": "3", "productType": "humble-bundle", "title": slug.title(), "url": f"/games/{slug}"}


def _page(*objects: dict) -> str:
    """A page in the shape Next.js ships: its data as an escaped string inside a push call."""
    return f'<!DOCTYPE html><html><body><script>self.__next_f.push([1,{json.dumps("b:" + json.dumps(["$", "div", None, {"bundles": list(objects)}]))}])</script></body></html>'


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_the_end_date_a_listing_states_is_written_as_iso_in_utc_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """One instant gives one text wherever the ETL runs. A date that names no zone is UTC: it is not moved as if it were the
    local time of the process."""
    _frozen(monkeypatch, clock)

    assert [etl._iso_utc(stated) for stated, _ in STATED] == [written for _, written in STATED]
    assert [etl._iso_utc(value) for value in (None, "", "   ", "soon", 1763143200, "2026-13-40T00:00:00Z")] == [None] * 6


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_every_bundle_of_a_listing_carries_its_end_date_with_its_zone_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """The same through the page: a record per bundle, each with the date the page states, in UTC."""
    _frozen(monkeypatch, clock)
    page = _page(_bundle("zoned", "2026-12-15T18:00:00.000Z"), _bundle("bare", "2026-12-15T18:00:00"), _bundle("undated", None))

    records = etl.embedded_bundles(page)

    assert [(record["title"], record["end_date"]) for record in records] == [("Zoned", "2026-12-15T18:00:00+00:00"), ("Bare", "2026-12-15T18:00:00+00:00"), ("Undated", None)]


def test_the_fallback_that_reads_a_javascript_object_states_the_date_as_it_came(root: Path) -> None:
    """Measured and left. The second reader of a bundle, from a JavaScript object: a date of the source is written as it came,
    with the zone it names or without one, and a count of seconds since the epoch names UTC. No clock is read."""
    scraper = etl.HumbleBundleScraper()

    def end_date(value):
        bundle = {"title": "Some Bundle", "url": "/games/some-bundle", "end_date": value}
        return scraper._extract_bundle_from_js_object(bundle, "games")["end_date"]

    assert end_date("2026-12-15T10:00:00.000-08:00") == "2026-12-15T10:00:00-08:00"  # the zone it came with (isoformat drops a zero fraction)
    assert end_date("2026-12-15T18:00:00") == "2026-12-15T18:00:00"  # no zone: none is added
    assert end_date(1763143200) == "2025-11-14T18:00:00+00:00"  # a count of seconds since the epoch
    assert (end_date("soon"), end_date(None)) == (None, None)
