"""Readers of the dashboard that meet a column of stamps (T-409, the mixed case).

From T-409 on, a file of ours mixes, from the first cycle after the deploy, the rows a run kept from the file
before (written without their zone, and read as UTC) with the rows it rebuilt through a model (written with it).
The shapes differ as well: ``isoformat()`` writes the fraction of a second only when it is not zero, and a source
may say ``Z``. Given no format, pandas 3 takes ONE from the first value of a column and raises on the rest; with
``errors="coerce"`` it answers NaT for them instead, and nobody sees it.

Every reader here is driven with the same instants said three ways: all with a zone, all without, and MIXED.
Fixtures only: each file is written under tmp_path, no file of data/ is read, and no request is made (the
addresses of the fixtures are https://example.invalid/…).

The last two sections are about the formatters of the tabs (one instant said the three ways has to give one
text) and about the two stamps the dashboard writes itself, which name UTC and their zone.
"""

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from src.web.dashboard.components import cinema_tab, digest_tab, games_tab, metrics_tab, notifications_tab, saved_items, skills_mcp_tab, spanish_public_aid_tab, videos_tab
from Tests.etl.clocks import madrid_clock, utc_clock

COLUMN_IDS = ["all with a zone", "all without", "MIXED"]

# --- Videos: videos_tab.py, VideoManager.load_data() ---------------------------------------------------------------
# The shapes the YouTube ETLs write to published_at: ``+00:00`` from a timestamp, ``Z`` from the day of upload, a
# fraction when the timestamp carries one, and nothing for a video whose date the source does not give.
VIDEO_COLUMNS = {
    "all with a zone": ["2026-11-26T23:30:00+00:00", "2026-11-28T12:20:00Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00+00:00", ""],
    "all without": ["2026-11-26T23:30:00", "2026-11-28T12:20:00", "2026-11-27T00:30:00.500000", "2026-11-25T09:00:00", ""],
    "MIXED": ["2026-11-26T23:30:00", "2026-11-28T12:20:00Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00", ""],
}
VIDEO_ORDER = ["Video 1", "Video 2", "Video 0", "Video 3", "Video 4"]  # newest first, the video without a date last
INSTANTS = [pd.Timestamp("2026-11-28 12:20:00", tz="UTC"), pd.Timestamp("2026-11-27 00:30:00.500000", tz="UTC"), pd.Timestamp("2026-11-26 23:30:00", tz="UTC"), pd.Timestamp("2026-11-25 09:00:00", tz="UTC"), pd.NaT]


def _channel(root: Path, name: str, stamps: list) -> None:
    """One theme of ``data/youtube/`` with a video per stamp."""
    folder = root / "data" / "youtube" / name
    folder.mkdir(parents=True)
    (folder / "youtube_videos.json").write_text(json.dumps([{"title": f"Video {index}", "url": f"https://example.invalid/{index}", "channel": "Chan", "published_at": stamp} for index, stamp in enumerate(stamps)]), encoding="utf-8")


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_videos_are_ordered_by_the_instant_whichever_way_their_stamps_say_it(monkeypatch: pytest.MonkeyPatch, tmp_path, name) -> None:
    """What ``VideoManager.load_data()`` reads from a channel's file: every row of another shape used to go NaT, so
    it sorted last although it was the newest."""
    _channel(tmp_path, name, VIDEO_COLUMNS[name])
    monkeypatch.setattr(videos_tab, "get_data_path", lambda *parts: str(tmp_path.joinpath("data", *parts)))

    manager = videos_tab.VideoManager()
    manager.load_data()

    frame = manager.video_data[name]
    assert frame["title"].tolist() == VIDEO_ORDER
    assert frame["published_date"].tolist() == INSTANTS


# --- Games: the loaders of games_tab.py ---------------------------------------------------------------------------
# The dates of the deals, of the bundles and of the sales are the source's (IsThereAnyDeal writes
# "2026-07-22T00:06:05.000Z", Humble "+00:00"); last_seen_at is a stamp of ours. Each reader here parses a date one
# value at a time (parse_date_universal) or names a format (``mixed``), so no column hands it one shape for all.
# These tests pin that: none of the lines changed.
STAMPS = {
    "all with a zone": ["2026-11-26T23:30:00+00:00", "2026-11-28T12:20:00.000Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00+00:00", None],
    "all without": ["2026-11-26T23:30:00", "2026-11-28T12:20:00.000", "2026-11-27T00:30:00.500000", "2026-11-25T09:00:00", None],
    "MIXED": ["2026-11-26T23:30:00", "2026-11-28T12:20:00.000Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00", None],
}
NEWEST_FIRST = ["Item 1", "Item 2", "Item 0", "Item 3", "Item 4"]
ENDING_FIRST = ["Item 3", "Item 0", "Item 2", "Item 1", "Item 4"]
ENDING_FIRST_INSTANTS = INSTANTS[3::-1] + [pd.NaT]
NEWEST = pd.Timestamp("2026-11-28 12:20:00", tz="UTC")
GAMES_NOW = pd.Timestamp("2026-12-06 18:00:00", tz="UTC")  # eight days after the newest
QUIET_OFFER = "⚠ La oferta más reciente es del 2026-11-28 (hace 8 días): la fuente lleva tiempo sin novedades."
QUIET_BUNDLE = "⚠ El pack más reciente es del 2026-11-28 (hace 8 días): la fuente lleva tiempo sin novedades."
HUMBLE = [  # dated by their end date, before and after every other row
    {"title": "Humble later", "link": "https://example.invalid/h0", "price": "Pay what you want", "end_date": "2026-11-29T12:00:00.000Z", "games": ["A"]},
    {"title": "Humble earlier", "link": "https://example.invalid/h1", "price": "Pay what you want", "end_date": "2026-11-24T12:00:00+00:00", "games": ["A"]},
]
GAME_KEYS = ["deals", "giveaways", "bundles", "new_releases", "trending"]


@pytest.fixture
def fresh_games(monkeypatch: pytest.MonkeyPatch) -> None:
    """The module keeps what it loaded in two dicts; each test starts without any."""
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", {key: pd.DataFrame() for key in GAME_KEYS})
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(GAME_KEYS, False))


def _items(field: str, stamps: list, **more) -> list[dict]:
    return [{"title": f"Item {index}", "link": f"https://example.invalid/{index}", field: stamp, **more} for index, stamp in enumerate(stamps)]


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_deals_are_ordered_by_the_instant_and_the_quiet_note_names_the_newest(monkeypatch: pytest.MonkeyPatch, fresh_games, name) -> None:
    """``load_deals_data()`` parses published one value at a time and sorts on it; the note reads the sorted column."""
    rows = _items("published", STAMPS[name], store="Steam", price="10", discount="-50%")
    monkeypatch.setattr(games_tab, "deals_repo", SimpleNamespace(get=lambda: {"results": rows}))

    games_tab.load_deals_data()

    frame = games_tab.ALL_GAMES_DATA["deals"]
    assert frame["title"].tolist() == NEWEST_FIRST
    assert games_tab.render_deals_sub_tab(frame, now=GAMES_NOW)[0].children == QUIET_OFFER


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_giveaways_are_ordered_by_the_instant_they_end(monkeypatch: pytest.MonkeyPatch, fresh_games, name) -> None:
    """``load_giveaways_data()``: the one that ends soonest goes first."""
    monkeypatch.setattr(games_tab, "giveaways_repo", SimpleNamespace(get=lambda: {"results": _items("expires", STAMPS[name])}))

    games_tab.load_giveaways_data()

    frame = games_tab.ALL_GAMES_DATA["giveaways"]
    assert frame["title"].tolist() == ENDING_FIRST
    assert frame["expiry_date"].tolist() == ENDING_FIRST_INSTANTS


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_bundles_share_one_timeline_whichever_way_their_dates_say_them(monkeypatch: pytest.MonkeyPatch, fresh_games, tmp_path, name) -> None:
    """``load_bundles_data()``: by the end date where the source gives one, else by the publication date."""
    (tmp_path / "bundles.json").write_text(json.dumps(_items("published", STAMPS[name], price="10.0", games=["Alpha"])), encoding="utf-8")
    (tmp_path / "humblebundles.json").write_text(json.dumps(HUMBLE), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, file_name: str(tmp_path / file_name))

    games_tab.load_bundles_data()

    frame = games_tab.ALL_GAMES_DATA["bundles"]
    assert frame["title"].tolist() == ["Humble later", "Item 1", "Item 2", "Item 0", "Item 3", "Humble earlier", "Item 4"]
    assert games_tab.render_bundles_sub_tab(frame, now=GAMES_NOW)[0].children == QUIET_BUNDLE


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_when_the_items_of_a_file_were_last_seen_is_read_whichever_way_they_say_it(tmp_path, name) -> None:
    """``_items_last_seen()`` reads the stamps of the items as text, each with the format of its own."""
    rows = [{"title": f"Item {index}", "last_seen_at": stamp} for index, stamp in enumerate(STAMPS[name])]
    nowhere = SimpleNamespace(data_path=tmp_path / "none.json")  # no file there: nothing else to date it by

    assert games_tab._items_last_seen(rows, nowhere) == NEWEST


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_a_tracker_puts_the_sale_that_ends_first_whichever_way_it_says_it(monkeypatch: pytest.MonkeyPatch, name) -> None:
    """``_tracker_frame()`` reads sale_end with ``format="mixed"``: among equal discounts, the one that ends first."""
    rows = [{"title": f"Item {index}", "discount_pct": 50, "sale_end": stamp} for index, stamp in enumerate(STAMPS[name])]
    repo = SimpleNamespace(is_available=lambda: True, get=lambda: {"results": rows})
    monkeypatch.setitem(games_tab.GAME_TRACKERS["eshop_jp"], "repos", {"eshop_jp_deals.json": repo})

    frame, not_renewed = games_tab._tracker_frame("eshop_jp", now=GAMES_NOW)

    assert frame["title"].tolist() == ENDING_FIRST
    assert frame["sale_end"].tolist() == ENDING_FIRST_INSTANTS
    assert not_renewed == {}


# --- The formatters of the tabs -----------------------------------------------------------------------------------
# One instant, 2026-11-28T12:20:00 UTC (13:20 in Madrid), said the three ways a file says it. A stamp without its zone is
# UTC: a formatter used to convert the stamps that carried theirs and leave the others on the wall clock they read (the
# digest, the cinema tab), and ``astimezone()`` alone takes a value without its zone for the time of the machine.
MOMENT = "2026-11-28T12:20:00"
SAID = [MOMENT + "+00:00", MOMENT, MOMENT + "Z"]
SAID_IDS = ["with +00:00", "without a zone", "with Z"]
SAID_CASES = list(zip(SAID, SAID_IDS))
A_MOMENT_AFTER = datetime(2026, 11, 28, 13, 20, tzinfo=UTC)
ANOTHER_ZONE = "2026-11-28T14:20:00+02:00"  # the same instant in a zone two hours ahead of UTC: its wall clock says 14:20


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


@pytest.mark.parametrize(("text", "way"), SAID_CASES, ids=SAID_IDS)
def test_the_digest_prints_the_week_in_the_hour_of_valencia_whichever_way_its_stamps_say_it(text: str, way: str) -> None:
    """``digest_tab._fmt_dt``: the header of the week, the freshness check and the days of the period."""
    assert digest_tab._fmt_dt(text) == "28 nov 2026 13:20"


def test_the_digest_prints_a_stamp_of_another_zone_at_its_instant() -> None:
    """``2026-11-28T14:20:00+02:00`` is 12:20 in UTC and 13:20 in Madrid: the instant is printed, not the wall clock of the stamp.

    ``_fmt_dt`` reads through ``read_stamp()`` (T-428); the module keeps the clock of Madrid it printed in.
    """
    assert digest_tab._fmt_dt(ANOTHER_ZONE) == "28 nov 2026 13:20"


@pytest.mark.parametrize(("text", "way"), SAID_CASES, ids=SAID_IDS)
def test_the_cinema_tab_says_when_it_was_updated_in_the_hour_of_the_cinemas_whichever_way_the_stamp_says_it(text: str, way: str) -> None:
    """``cinema_tab._updated_line`` reads ``generated_at`` of the status file."""
    assert cinema_tab._updated_line({"generated_at": text}) == "Actualizado: 28 nov 2026 · 13:20"


def test_the_cinema_tab_prints_a_stamp_of_another_zone_at_its_instant() -> None:
    """``_updated_line`` reads through ``read_stamp()`` and keeps the clock of Madrid (T-428): ``+02:00`` is 13:20 there."""
    assert cinema_tab._updated_line({"generated_at": ANOTHER_ZONE}) == "Actualizado: 28 nov 2026 · 13:20"


def test_the_cinema_tab_reads_the_day_and_the_time_of_a_pass_as_the_listing_prints_them() -> None:
    """T-428: ``_day`` and ``_start`` read the date of a source, and stay as they are.

    A day printed ``YYYY-MM-DD`` and a time printed ``HH:MM`` on the listing of a cinema: no stamp of ours reaches them. The
    tab gives the time the zone of Madrid, and a time that is no clock time starts never.
    """
    assert cinema_tab._day("2026-11-28") == date(2026, 11, 28) and cinema_tab._day("28/11/2026") is None

    assert cinema_tab._start({"time": "19:30"}, date(2026, 11, 28)) == datetime(2026, 11, 28, 19, 30, tzinfo=cinema_tab._MADRID)
    assert cinema_tab._start({"time": "7:30 pm"}, date(2026, 11, 28)) == cinema_tab._NEVER


@pytest.mark.parametrize(("text", "way"), SAID_CASES, ids=SAID_IDS)
def test_the_age_of_a_rule_is_one_age_whichever_way_its_stamp_says_it(text: str, way: str) -> None:
    """``notifications_tab._format_created``: a rule dated before T-409, without its zone, is a rule dated in UTC."""
    assert notifications_tab._format_created(text) == "28 nov 2026 12:20 UTC"


def test_the_age_of_a_rule_dated_in_another_zone_is_its_instant() -> None:
    """``_format_created`` reads through ``read_stamp()`` (T-428): ``+02:00`` is 12:20 in UTC, the clock the line prints."""
    assert notifications_tab._format_created(ANOTHER_ZONE) == "28 nov 2026 12:20 UTC"


def test_the_rules_of_a_mixed_list_are_each_dated_the_same() -> None:
    """A list of rules dated before and after T-409: one card per rule, and one date for the three shapes."""
    rules = [{"id": f"rule_{index}", "name": "X", "created_at": text} for index, text in enumerate(SAID)]
    texts = _texts(notifications_tab.render_rules_list(rules))

    assert texts.count("Creada: ") == 3
    assert [text for text in texts if text.endswith(" UTC")] == ["28 nov 2026 12:20 UTC"] * 3


@pytest.mark.parametrize(("text", "way"), SAID_CASES, ids=SAID_IDS)
def test_the_metrics_tab_prints_one_instant_one_way(text: str, way: str) -> None:
    """``metrics_tab._format_datetime``: a stamp without its zone is UTC, and is printed in UTC."""
    assert metrics_tab._format_datetime(text) == "28 nov 2026 12:20 UTC"


def test_the_metrics_tab_prints_a_stamp_of_another_zone_at_its_instant() -> None:
    """``_format_datetime`` and ``_parse_datetime`` read through ``read_stamp()`` (T-428): ``+02:00`` is 12:20 in UTC, the aware clock of the tab.

    ``_parse_datetime`` used to answer a stamp with another offset on the clock of the stamp (``14:20+02:00``): the instant was
    right, and its docstring promises an aware UTC datetime. ``_format_datetime`` converted on its own, and printed right.
    """
    assert metrics_tab._format_datetime(ANOTHER_ZONE) == "28 nov 2026 12:20 UTC"
    parsed = metrics_tab.MetricsManager()._parse_datetime(ANOTHER_ZONE)
    assert parsed == datetime(2026, 11, 28, 12, 20, tzinfo=UTC) and parsed.utcoffset() == timedelta(0)


def test_the_metrics_tab_parses_the_ways_to_one_clock_and_sorts_them() -> None:
    """One stamp with a zone, one without and one in another zone: sorted by their instants (aware moments already were), and
    every one of them on the aware clock of UTC (the third used to stay on ``+02:00``)."""
    parse = metrics_tab.MetricsManager()._parse_datetime

    parsed = sorted(parse(text) for text in (MOMENT + "+00:00", MOMENT, ANOTHER_ZONE, "2026-11-27T12:20:00"))

    assert [moment.isoformat() for moment in parsed] == ["2026-11-27T12:20:00+00:00", "2026-11-28T12:20:00+00:00", "2026-11-28T12:20:00+00:00", "2026-11-28T12:20:00+00:00"]


@pytest.mark.parametrize(("text", "way"), SAID_CASES, ids=SAID_IDS)
def test_skills_and_mcps_reads_the_stamp_of_a_ranking_whichever_way_it_is_said(text: str, way: str) -> None:
    """``skills_mcp_tab``: the day of a record, and the line that says when the ranking was read."""
    records = [{"snapshot_at": text, "first_seen": text}]

    assert skills_mcp_tab._format_date(text) == "2026-11-28"
    assert skills_mcp_tab._header("skills_sh_trending", records, A_MOMENT_AFTER, "skills.sh").children[0].children == "Actualizado: 2026-11-28 12:20 UTC · 1 elementos"


def test_skills_and_mcps_reads_a_stamp_of_another_zone_at_its_instant() -> None:
    """``_parse_iso`` reads through ``read_stamp()`` and names the zone with ``in_utc()`` (T-428): ``+02:00`` answers on the clock of UTC.

    It used to answer a stamp with another offset on the clock of the stamp (``14:20+02:00``). The day, the line of the header and
    the comparison with ``now`` converted on their own, so the page was right.
    """
    parsed = skills_mcp_tab._parse_iso(ANOTHER_ZONE)

    assert parsed == datetime(2026, 11, 28, 12, 20, tzinfo=UTC) and parsed.utcoffset() == timedelta(0)
    assert skills_mcp_tab._format_date(ANOTHER_ZONE) == "2026-11-28"
    line = skills_mcp_tab._header("skills_sh_trending", [{"snapshot_at": ANOTHER_ZONE}], A_MOMENT_AFTER, "skills.sh").children[0].children
    assert line == "Actualizado: 2026-11-28 12:20 UTC · 1 elementos"


def test_the_line_of_a_ranking_takes_the_newest_of_a_mixed_list() -> None:
    """Two records, one stamped without its zone and one with another offset: the newest is the second, and nothing raises."""
    records = [{"snapshot_at": "2026-11-28T13:20:00+01:00"}, {"snapshot_at": "2026-11-28T11:20:00"}]  # 12:20 UTC, then an hour before

    line = skills_mcp_tab._header("skills_sh_trending", records, datetime(2026, 11, 28, 14, 0, tzinfo=UTC), "skills.sh").children[0].children

    assert line == "Actualizado: 2026-11-28 12:20 UTC · 2 elementos"


def test_a_stamp_without_its_zone_that_reaches_the_header_of_skills_and_mcps_is_utc() -> None:
    """``_format_stamp`` is handed aware instants by ``_parse_iso``; a value without its zone is UTC, as everywhere, and
    ``astimezone()`` alone took it for the time of the machine."""
    naked = datetime(2026, 12, 1, 3, 50)

    assert skills_mcp_tab._format_stamp(naked) == skills_mcp_tab._format_stamp(naked.replace(tzinfo=UTC)) == "2026-12-01 03:50 UTC"


def test_a_date_without_its_zone_is_the_day_of_spain_too() -> None:
    """``games_tab.format_display_date``: a zoned date showed the day of Spain, a naked one the day of its own wall clock."""
    late = datetime(2026, 11, 26, 23, 30)  # half past midnight on the 27th in Spain

    assert games_tab.format_display_date(late) == games_tab.format_display_date(late.replace(tzinfo=UTC)) == "2026-11-27"


DEAL_DAYS = ["2026-11-28", "2026-11-27", "2026-11-27", "2026-11-25", "N/A"]  # in the order of the table: Item 0 is dated 23:30 UTC, the 27th in Spain
BUNDLE_DAYS = ["2026-11-29", "N/A", "N/A", "N/A", "N/A", "2026-11-24", "N/A"]  # only Humble dates its bundles


def _last_cells(table: Any) -> list:
    """The last cell of every row of a table of the games tab, where the date goes."""
    return [row.children[-1].children for row in table.children[1].children]


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_the_day_a_deal_was_published_is_spain_s_whichever_way_its_date_is_said(monkeypatch: pytest.MonkeyPatch, fresh_games, name) -> None:
    """``render_deals_sub_tab()``: the loader hands ``format_display_date`` one aware instant per row."""
    rows = _items("published", STAMPS[name], store="Steam", price="10", discount="-50%")
    monkeypatch.setattr(games_tab, "deals_repo", SimpleNamespace(get=lambda: {"results": rows}))
    games_tab.load_deals_data()

    table = games_tab.render_deals_sub_tab(games_tab.ALL_GAMES_DATA["deals"], now=GAMES_NOW)[-1]

    assert _last_cells(table) == DEAL_DAYS


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_the_end_date_of_a_bundle_is_spain_s_day_whichever_way_it_is_said(monkeypatch: pytest.MonkeyPatch, fresh_games, tmp_path, name) -> None:
    """``render_bundles_sub_tab()``: the dates are parsed value by value when the file is read; the column ``:528`` reads
    holds those instants already, not text."""
    (tmp_path / "bundles.json").write_text(json.dumps(_items("published", STAMPS[name], price="10.0", games=["Alpha"])), encoding="utf-8")
    (tmp_path / "humblebundles.json").write_text(json.dumps(HUMBLE), encoding="utf-8")
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, file_name: str(tmp_path / file_name))
    games_tab.load_bundles_data()

    table = games_tab.render_bundles_sub_tab(games_tab.ALL_GAMES_DATA["bundles"], now=GAMES_NOW)[1]

    assert _last_cells(table) == BUNDLE_DAYS


@pytest.mark.parametrize("name", COLUMN_IDS)
def test_the_aids_tab_dates_its_files_by_the_file_and_never_by_a_stamp_of_the_rows(tmp_path, monkeypatch: pytest.MonkeyPatch, name) -> None:
    """``spanish_public_aid_tab.py:506``: ``updated`` is the modification time of each file, aware, as the repository
    answers it; the stamps of the rows never reach the footnote, so no list there is mixed and nothing is read naked."""
    evening = datetime(2026, 12, 6, 18, 0, tzinfo=UTC)
    path = tmp_path / "burjassot_latest.json"
    rows = [{"title": f"Ayuda {index}", "kind": "call", "territory": "burjassot", "last_updated": stamp, "scraping_timestamp": stamp} for index, stamp in enumerate(STAMPS[name][:4])]
    path.write_text(json.dumps({"metadata": {}, "items": rows}), encoding="utf-8")
    os.utime(path, (evening.timestamp(), evening.timestamp()))
    files = {"burjassot": {"name": "Burjassot", "path": path, "territory": "burjassot"}}
    monkeypatch.setattr(spanish_public_aid_tab, "AID_FILES", files)
    monkeypatch.setattr(spanish_public_aid_tab, "AID_REPOSITORIES", {key: spanish_public_aid_tab.AidRecordsRepository(key, entry["path"], entry["territory"]) for key, entry in files.items()})

    records, status = spanish_public_aid_tab.load_aid_records()

    assert len(records) == 4 and status["burjassot"]["error"] is None
    assert abs(status["burjassot"]["updated"] - evening) < timedelta(seconds=1)  # the file's time, with its zone
    assert spanish_public_aid_tab._footnote(records, status).children[0].children[0] == f"Última actualización: {evening.astimezone():%d/%m/%Y %H:%M}. "


# --- The stamps the dashboard writes -------------------------------------------------------------------------------
# The tab of the alerts and the saved items dated what they wrote with a clock that names no zone (T-409).
EVENING = datetime(2026, 12, 6, 18, 0)
CLOCKS = {"Madrid's clock": madrid_clock, "UTC's clock": utc_clock}


@pytest.mark.parametrize("clock", list(CLOCKS), ids=list(CLOCKS))
def test_a_saved_item_says_when_it_was_saved_in_utc_whatever_the_clock(tmp_path, monkeypatch: pytest.MonkeyPatch, clock: str) -> None:
    """``saved_items.toggle_saved()`` dated the record with the clock of the machine, to the second, without its zone."""
    saved = tmp_path / "garden" / "saved_items.json"
    monkeypatch.setattr(saved_items, "SAVED_FILE", saved)
    monkeypatch.setattr(saved_items, "_saved_stamp", None)
    monkeypatch.setattr(saved_items, "datetime", CLOCKS[clock](EVENING.replace(tzinfo=UTC)), raising=False)
    monkeypatch.setattr(saved_items, "utc_now", lambda: EVENING, raising=False)

    assert saved_items.toggle_saved({"title": "Un artículo", "url": "https://example.invalid/a", "tab": "news"}) is True

    written = json.loads(saved.read_text(encoding="utf-8"))[0]["saved_at"]
    assert written == "2026-12-06T18:00:00+00:00"
    assert datetime.fromisoformat(written) == EVENING.replace(tzinfo=UTC)
