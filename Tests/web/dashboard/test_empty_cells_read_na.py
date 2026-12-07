"""A cell of the tables of Learning and Games reads «N/A» when its value is empty, as it does when its key is missing (T-473).

``row.get(key, "N/A")`` fills a missing key alone. A value the catalog left empty went to the cell as it came: ``None`` and
a float that is not a number from a column nobody filled, ``""`` or a blank where a text should be. The cell stayed empty.
T-444 gave the Coursera cells a reader that paints «N/A» for an empty value too; the other tables of Learning and the four
of Games read through it since T-473: ``cell(row, key)`` and ``filled(value)``, in ``src/web/dashboard/utils.py``.

Nothing else moves on screen, and each table says so here three times: a value that says something is painted as it came,
the same text of the same type inside its link, with the link it had; a missing key paints «N/A» as it did; and an empty
value reads «N/A», where the cell was empty before. The rows are built in memory: no file is read, and nothing under
data/ is touched.
"""

import dash_bootstrap_components as dbc
import pandas as pd
import pytest
from dash import html

from src.web.dashboard.components import courses_tab, games_tab

ADDRESS = "https://example.invalid/a"  # made up for these tests: the host of an address that resolves to nothing
NA = "N/A"
# What an empty value looks like in a frame: nothing, an empty text, the gap of a column nobody filled, a blank.
EMPTY = [None, "", float("nan"), "   "]
# What a value that says something looks like in each key the fix reads.
SAYS = {
    "title": "A title of its own",
    "institution": "A university",
    "subject": "Data science",
    "language": "English",
    "category": "Development",
    "subcategory": "Web Development",
    "duration": "2 hours",
    "duration_es": "33 min",
    "level": "Intermediate",
    "description": "What the course is about",
    "course_type": "lab",
    "rating_stars": "★★★☆☆",
    "detected_str": "2026-11-27",
    "store": "Steam",
    "game_count_numeric": 3,
    "author": "A studio",
}

# (the table, what paints it, the keys the fix reads and the column each one paints, the key of the link of its title)
TABLES = [
    ("coursera", courses_tab.create_coursera_table, {0: "title", 1: "institution", 2: "subject", 3: "language", 4: "duration"}, "url"),
    ("udemy", courses_tab.create_udemy_table, {0: "title", 1: "language", 2: "category", 3: "subcategory"}, "url"),
    ("ms-applied", lambda df: courses_tab._ms_credentials_table(df, "applied"), {0: "title", 1: "subject", 2: "level", 4: "detected_str"}, "url"),
    ("aws", courses_tab._aws_skills_table, {0: "title", 1: "description", 2: "detected_str"}, "url"),
    ("gcp", courses_tab._gcp_skills_table, {0: "title", 1: "course_type", 2: "description", 3: "duration", 4: "level", 5: "detected_str"}, "url"),
    ("linkedin", courses_tab._linkedin_table, {0: "title", 1: "subject", 2: "duration_es", 3: "rating_stars"}, "url"),
    ("games-bundles", games_tab.render_bundles_sub_tab, {0: "title", 1: "store", 3: "game_count_numeric"}, "link"),
    ("games-deals", games_tab.render_deals_sub_tab, {0: "title", 1: "store"}, "link"),
    ("games-giveaways", games_tab.render_giveaways_sub_tab, {0: "title"}, "link"),
    ("games-trending", games_tab.render_trending_sub_tab, {0: "title", 1: "author"}, "link"),
]
THE_TABLES = [table[0] for table in TABLES]


@pytest.fixture(autouse=True)
def games_as_after_a_load_that_read_every_file(monkeypatch):
    """The four tables of Games paint only when their source was read; no file is read here."""
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(("bundles", "deals", "giveaways", "trending"), True))


def _table(painted) -> dbc.Table:
    """The table in what a painter returns: the table alone, or the list where a line goes above it."""
    return painted if isinstance(painted, dbc.Table) else next(part for part in painted if isinstance(part, dbc.Table))


def _row(table: dbc.Table) -> list:
    """The cells of the first row of the body."""
    return table.children[1].children[0].children


def _painted(table: dbc.Table, column: int):
    """What the row holds at ``column``: the text of its link when the cell is one."""
    cell = _row(table)[column]
    return cell.children.children if isinstance(cell.children, html.A) else cell.children


def _one_row(link_key: str, values: dict) -> pd.DataFrame:
    """A frame of one row: ``values`` by key, and the link of its title. A key left out of ``values`` is missing."""
    return pd.DataFrame([{link_key: ADDRESS} | values])


@pytest.mark.parametrize(("name", "paint", "keys", "link_key"), TABLES, ids=THE_TABLES)
def test_an_empty_value_of_a_cell_reads_na(name, paint, keys: dict[int, str], link_key: str) -> None:
    """A key that holds nothing, an empty text, a blank or the gap of its column reads «N/A» in every cell the fix reads."""
    for value in EMPTY:
        table = _table(paint(_one_row(link_key, dict.fromkeys(keys.values(), value))))
        for column, key in keys.items():
            assert _painted(table, column) == NA, f"{name}: the cell of {key!r} when the row holds {value!r}"


@pytest.mark.parametrize(("name", "paint", "keys", "link_key"), TABLES, ids=THE_TABLES)
def test_a_value_that_says_something_is_painted_as_it_came(name, paint, keys: dict[int, str], link_key: str) -> None:
    """The same text of the same type in the cell, and the title inside its link with the address it was given."""
    table = _table(paint(_one_row(link_key, {key: SAYS[key] for key in keys.values()})))
    for column, key in keys.items():
        painted = _painted(table, column)
        assert painted == SAYS[key] and type(painted) is type(SAYS[key]), f"{name}: {key!r}"
    link = _row(table)[0].children
    assert isinstance(link, html.A) and link.children == SAYS["title"] and link.href == ADDRESS and link.target == "_blank"


@pytest.mark.parametrize(("name", "paint", "keys", "link_key"), TABLES, ids=THE_TABLES)
def test_a_missing_key_paints_na_as_it_did(name, paint, keys: dict[int, str], link_key: str) -> None:
    """A row that carries none of the keys: every cell reads «N/A», as ``get(key, "N/A")`` painted it before T-473."""
    table = _table(paint(_one_row(link_key, {})))
    assert [_painted(table, column) for column in keys] == [NA] * len(keys), name
