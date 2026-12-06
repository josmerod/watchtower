"""Readers of the dashboard that meet a column of stamps (T-409, the mixed case).

From T-409 on, a file of ours mixes, from the first cycle after the deploy, the rows a run kept from the file
before (written without their zone, and read as UTC) with the rows it rebuilt through a model (written with it).
The shapes differ as well: ``isoformat()`` writes the fraction of a second only when it is not zero, and a source
may say ``Z``. Given no format, pandas 3 takes ONE from the first value of a column and raises on the rest; with
``errors="coerce"`` it answers NaT for them instead, and nobody sees it.

Every reader here is driven with the same instants said three ways: all with a zone, all without, and MIXED.
Fixtures only: each file is written under tmp_path, no file of data/ is read, and no request is made (the
addresses of the fixtures are https://example.invalid/…).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.web.dashboard.components import games_tab, videos_tab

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
