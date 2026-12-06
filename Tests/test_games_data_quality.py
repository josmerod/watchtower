"""What the Games tab makes of the files of ``data/games/`` (T-424).

Until 2026-12-06 three of these tests opened the real ``data/games/`` of the checkout, checked that each file was a list of
dictionaries with a ``title``, and skipped when a file was missing. They tested what the ETLs had left on one machine: in CI,
without data, two of them skipped and the third passed without one assertion. Now every file is a double written under
``tmp_path`` (a good list, a broken one, an empty file, an empty list, one that is not a list), and what is proven is about
the code that reads those files: the four loaders of the Games tab and their tables. Nothing here reads ``data/``, and no
test is skipped.

Every address here is made up (``https://example.invalid/...``).
"""

import json

import pandas as pd
import pytest
from dash import html

from src.web.dashboard.components import games_tab

NOW = pd.Timestamp("2026-12-06T19:00:00Z")
KEYS = ["deals", "giveaways", "bundles", "new_releases", "trending"]  # the keys of the two dicts the loaders fill

# The key of a subtab, the file its loader reads, and a record as its ETL writes it.
FILES = {"bundles": "bundles.json", "deals": "deals.json", "giveaways": "giveaways.json", "trending": "itchio_trending.json"}
RECORDS = {
    "bundles": {"title": "A bundle", "link": "https://example.invalid/3", "published": "2026-12-05T10:00:00Z", "price": "1.0", "games": ["Alpha"]},
    "deals": {"title": "A deal", "link": "https://example.invalid/1", "store": "Steam", "price": "9.99", "discount": "-50%", "published": "2026-12-05T10:00:00Z"},
    "giveaways": {"title": "A giveaway", "link": "https://example.invalid/2", "published": "2026-12-05T10:00:00Z", "expires": "2026-12-07T10:00:00Z"},
    "trending": {"title": "A trending game", "link": "https://example.invalid/4", "author": "Studio", "price": 4.99},
}
LOADERS = {
    "bundles": games_tab.load_bundles_data,
    "deals": games_tab.load_deals_data,
    "giveaways": games_tab.load_giveaways_data,
    "trending": games_tab.load_trending_data,
}

# What a file holds when it is not the list the ETL writes: the answer of an error, bare values, a list of bare values.
NOT_A_LIST = [
    ("an object", '{"error": "quota exceeded", "error_id": 403}'),
    ("a string", '"not a list"'),
    ("a number", "403"),
    ("nothing", "null"),
    ("a list of numbers", "[1, 2, 3]"),
]


def _tab_reading(monkeypatch: pytest.MonkeyPatch, tmp_path, file_name: str, text: str) -> None:
    """The tab with nothing loaded yet, reading its files under ``tmp_path``, where ``file_name`` holds ``text``."""
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", {key: pd.DataFrame() for key in KEYS})
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(KEYS, False))
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))
    # Two files are read through a repository, whose path is fixed when it is built
    for name, attribute in (("deals.json", "deals_repo"), ("giveaways.json", "giveaways_repo")):
        monkeypatch.setattr(games_tab, attribute, games_tab.GamesRepository(str(tmp_path / name)))
    (tmp_path / file_name).write_text(text, encoding="utf-8")


def _table(key: str, frame: pd.DataFrame):
    """What the subtab of ``key`` shows for ``frame``."""
    if key == "deals":
        return games_tab.render_deals_sub_tab(frame, now=NOW)
    if key == "bundles":
        return games_tab.render_bundles_sub_tab(frame, now=NOW)
    return {"giveaways": games_tab.render_giveaways_sub_tab, "trending": games_tab.render_trending_sub_tab}[key](frame)


def _links(node) -> list[tuple[object, object]]:
    """The text and the address of every link of a component tree, in document order."""
    if isinstance(node, html.A):
        return [(node.children, node.href)]
    if isinstance(node, (list, tuple)):
        return [link for child in node for link in _links(child)]
    children = getattr(node, "children", None)
    return _links(children) if children is not None else []


@pytest.mark.parametrize("key", sorted(FILES))
def test_a_good_list_shows_each_title_as_a_link_to_its_address(monkeypatch: pytest.MonkeyPatch, tmp_path, key: str) -> None:
    """A record as its ETL writes it reaches the table under its own title, and the title opens the record's address."""
    record = RECORDS[key]
    _tab_reading(monkeypatch, tmp_path, FILES[key], json.dumps([record]))

    LOADERS[key]()

    assert games_tab.DATA_LOADED_SUCCESSFULLY[key] is True
    assert _links(_table(key, games_tab.ALL_GAMES_DATA[key])) == [(record["title"], record["link"])]


@pytest.mark.parametrize("text, name", [("{not json", "a broken file"), ("", "an empty file")], ids=["broken", "empty-file"])
@pytest.mark.parametrize("key", sorted(FILES))
def test_a_file_that_could_not_be_read_is_not_loaded_and_shows_no_row(monkeypatch: pytest.MonkeyPatch, tmp_path, key: str, text: str, name: str) -> None:
    """A file with no whole JSON is not an answer with nothing in it: nothing was read, the subtab says so, and the tab goes on."""
    _tab_reading(monkeypatch, tmp_path, FILES[key], text)

    LOADERS[key]()

    assert games_tab.DATA_LOADED_SUCCESSFULLY[key] is False, f"{name} counts as loaded"
    assert games_tab.ALL_GAMES_DATA[key].empty
    assert _links(_table(key, games_tab.ALL_GAMES_DATA[key])) == []


@pytest.mark.parametrize("key", sorted(FILES))
def test_an_empty_list_is_loaded_as_an_answer_with_nothing_in_it(monkeypatch: pytest.MonkeyPatch, tmp_path, key: str) -> None:
    """A day without a deal, a bundle or a giveaway is a file that holds ``[]``: the tab loaded it, and it has no row to show."""
    _tab_reading(monkeypatch, tmp_path, FILES[key], "[]")

    LOADERS[key]()

    assert games_tab.DATA_LOADED_SUCCESSFULLY[key] is True
    assert games_tab.ALL_GAMES_DATA[key].empty
    assert _links(_table(key, games_tab.ALL_GAMES_DATA[key])) == []


@pytest.mark.parametrize("text", [text for _, text in NOT_A_LIST], ids=[name for name, _ in NOT_A_LIST])
@pytest.mark.parametrize("key", sorted(FILES))
def test_a_file_that_is_not_a_list_states_no_title_and_none_is_shown(monkeypatch: pytest.MonkeyPatch, tmp_path, key: str, text: str) -> None:
    """The loaders disagree on whether such a file is loaded, and some keep a row of it; no title is invented for the table."""
    _tab_reading(monkeypatch, tmp_path, FILES[key], text)

    LOADERS[key]()

    frame = games_tab.ALL_GAMES_DATA[key]
    if "title" in frame.columns:
        assert all(pd.isna(title) for title in frame["title"]), frame["title"].tolist()
    assert all(not text_of_link for text_of_link, _ in _links(_table(key, frame)))


@pytest.mark.parametrize(
    "written, expected",
    [("$19.99", 19.99), ("€15.50", 15.50), ("Free", 0.0), ("$0", 0.0), ("", 0.0), (None, 0.0), ("invalid", 0.0)],
)
def test_price_parsing_functionality(written, expected) -> None:
    """The price a record states is read, and one it does not state is nothing."""
    assert games_tab.parse_price(written) == expected, f"Failed to parse price: {written}"


def test_games_tab_component_exists() -> None:
    """The module of the tab is imported with its repositories, and the helpers its tables use read a price and a date."""
    assert games_tab.parse_price("$10") == 10.0
    assert games_tab.parse_price("Free") == 0.0
    # T-094: date parsing now delegates to the shared universal parser
    assert games_tab.parse_date_universal("2024-05-01T10:00:00Z", "Games") is not None
