"""The loads of Games go through the logger of the module, each line at the level of the word it begins with (T-422).

``games_tab.py`` took no logger: its four loaders and the frame of its price trackers said what they read through
twenty ``print`` lines, which went to the console of the dashboard's process and never to ``logs/watchtower.log``.
The module takes ``logger = get_logger(__name__)`` now, as every module of the dashboard does. Each line keeps its
words, prefix included (``Info (Deals): Loaded 2 deals.``), and goes out at the level its first word names: ``Info``
is INFO, ``Warning`` WARNING, ``Error`` ERROR. A line that begins with no word ("Attempted to load all games data.")
goes out at DEBUG.

A file that is not a list of records, the shape every ETL of the tab writes, is one line at ERROR and no table (T-436).

The packs of GG.deals are read only with a key the user opts into (``GGDEALS_API_KEY``): without it their ETL writes
no file, and on every start of the dashboard without the key the loader of the packs warned that the file was not
there. The tab asks for the key as the ETL does, by its variable in the environment: without it the missing file is
said at DEBUG, naming the cause and not as a warning (a reader of the log counts the lines that begin with
"Warning"), and with it the line warns as before (T-478). The fixture of the sources unsets
the variable, so no case depends on the machine, and one case sets a word that was made up for it.

Every source reads, or misses, its file under the directory of the test (fixtures only: nothing under data/ is read
or written), and each case reads what the module's logger wrote and that nothing was printed. What an error line may
say of a failed request is T-410's (``test_log_types_app_and_utilities``). The stand-alone block under ``__main__``
cannot be run by a test: the module is read as source for it.
"""

import ast
import json
import logging
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pytest

from src.web.dashboard.components import games_tab
from Tests.web.dashboard import log_types_support as say

INFO, WARNING, ERROR, DEBUG = logging.INFO, logging.WARNING, logging.ERROR, logging.DEBUG

# The records the ETLs write; their addresses are made up for these tests (the host resolves to nothing)
DEALS = [
    {"title": "Cheap at 93 percent", "link": "https://example.invalid/1", "store": "Fanatical", "price": "0.47", "discount": "-93%", "published": "2026-07-22T00:06:05.000Z"},
    {"title": "Everything off", "link": "https://example.invalid/3", "store": "GOG", "price": "0", "discount": "-100%", "published": "2026-07-20T10:00:00.000Z"},
]
BUNDLES = [
    {"title": "Bundle of two", "link": "https://example.invalid/b1", "price": "10.0", "published": "2026-07-22T10:00:00.000Z", "games": ["Alpha", "Beta"]},
    {"title": "Old bundle", "link": "https://example.invalid/b2", "price": "5.0", "published": "2026-06-01T10:00:00.000Z", "games": []},
]
TRENDING = [{"title": "Itch trending game", "link": "https://example.invalid/t", "author": "Studio", "price": 4.99}]
GIVEAWAYS = [
    {"title": "Dead Age 2 on GOG", "link": "https://example.invalid/g2", "published": "2026-11-27T16:39:24.000Z", "expires": "2026-11-30T14:00:23Z"},
    {"title": "Vertical Drop Heroes HD on Fanatical", "link": "https://example.invalid/g1", "published": "2026-11-27T16:45:12.000Z", "expires": "2026-11-28T23:59:00Z"},
]
KEYS = ("deals", "giveaways", "bundles")

# The three files the loader of the packs reads, in its order
BUNDLE_FILES = ("bundles.json", "humblebundles.json", "ggdeals_bundles.json")
PathOf = Callable[[str], str]


@pytest.fixture
def sources(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Every source reads, or misses, its file under the directory of the test, and the two dictionaries of the module start empty: never data/.

    The two repositories of the module are built at import on the path of the real ``data/``: they are built again here.
    """
    monkeypatch.setattr(games_tab, "ALL_GAMES_DATA", dict.fromkeys(KEYS, pd.DataFrame()))
    monkeypatch.setattr(games_tab, "DATA_LOADED_SUCCESSFULLY", dict.fromkeys(KEYS, False))
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(tmp_path / name))
    monkeypatch.delenv("GGDEALS_API_KEY", raising=False)  # a key set on this machine changes nothing: each case says whether it has one (T-478)
    for source in ("deals", "giveaways"):
        monkeypatch.setattr(games_tab, f"{source}_repo", games_tab.GamesRepository(str(tmp_path / f"{source}.json")))
    return tmp_path


# --- Ways to lay the files out before a load ---


def nothing(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """No file at all, as on a checkout whose ETLs never ran."""


def a_file(name: str, rows: list) -> Callable[[pytest.MonkeyPatch, Path], None]:
    """Write ``rows`` as JSON under the directory of the test, as ``name``."""

    def prepare(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        (root / name).write_text(json.dumps(rows), encoding="utf-8")

    return prepare


def the_three_files(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The three files of the packs with the records their ETLs write; the addresses are made up for these tests."""
    for name, rows in (
        ("bundles.json", BUNDLES),
        ("humblebundles.json", [{"title": "Humble choice", "link": "https://example.invalid/h1", "price": 1.0, "end_date": "2026-12-11T14:05:39.862597+00:00", "games": ["A", "B"]}]),
        ("ggdeals_bundles.json", [{"title": "GG bundle", "link": "https://example.invalid/g1", "store": "GG.deals", "price": 2.0, "currency": "EUR", "items_count": 3, "games": ["A"]}]),
    ):
        a_file(name, rows)(monkeypatch, root)


def a_repository_that_cannot_be_read(name: str) -> Callable[[pytest.MonkeyPatch, Path], None]:
    """The repository ``name`` of the module raises a local error from ``get``."""

    def prepare(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
        monkeypatch.setattr(games_tab, name, say.Broken(say.local_error()))

    return prepare


def a_tracker_file_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The file of a tracker of prices is there, and reading it fails."""
    monkeypatch.setitem(games_tab.GAME_TRACKERS["eshop_jp"], "repos", {"eshop_jp_deals.json": say.Broken(say.local_error(), {"is_available": lambda: True})})


# --- What the loaders write ---


def not_found(kind: str, name: str, path: PathOf) -> tuple[int, str]:
    """A file that is not there and that its source should have written: a warning."""
    return (WARNING, f"Warning ({kind}): File not found at {path(name)}")


def no_key_no_file(name: str, path: PathOf) -> tuple[int, str]:
    """The file of a source whose ETL needs a key that is not set: said at DEBUG, naming the cause, and not as a warning (T-478)."""
    return (DEBUG, f"Bundles: no file at {path(name)}: its ETL writes one only with a key in {games_tab.GGDEALS_ENV_KEY}, and none is set.")


def no_bundle_file(path: PathOf) -> list[tuple[int, str]]:
    """What the loader of the packs writes when no file is there and no key is set: a warning for the two files whose ETLs need no key, the one of GG.deals at DEBUG, then the one that closes the load."""
    return [not_found("Bundles", "bundles.json", path), not_found("Bundles", "humblebundles.json", path), no_key_no_file("ggdeals_bundles.json", path), (WARNING, "Warning (Bundles): No bundle files found or processed.")]


LINES = [
    pytest.param(a_file("deals.json", DEALS), games_tab.load_deals_data, lambda path: [(INFO, "Info (Deals): Loaded 2 deals.")], id="deals-loaded"),
    pytest.param(a_repository_that_cannot_be_read("deals_repo"), games_tab.load_deals_data, lambda path: [(ERROR, "Error (Deals): KeyError: 'title'")], id="deals-unreadable"),
    pytest.param(nothing, games_tab.load_bundles_data, no_bundle_file, id="bundles-no-file"),
    pytest.param(
        a_file("bundles.json", BUNDLES),
        games_tab.load_bundles_data,
        lambda path: [(INFO, "Info (Bundles): Loaded 2 bundles from bundles.json."), not_found("Bundles", "humblebundles.json", path), no_key_no_file("ggdeals_bundles.json", path), (INFO, "Info (Bundles): Combined total of 2 bundles.")],
        id="bundles-one-file",
    ),
    pytest.param(
        a_file("bundles.json", []),
        games_tab.load_bundles_data,
        lambda path: [(INFO, f"Info (Bundles): File {path('bundles.json')} was empty."), not_found("Bundles", "humblebundles.json", path), no_key_no_file("ggdeals_bundles.json", path)],
        id="bundles-an-empty-file",
    ),
    pytest.param(nothing, games_tab.load_trending_data, lambda path: [not_found("Trending", "itchio_trending.json", path)], id="trending-no-file"),
    pytest.param(a_file("itchio_trending.json", TRENDING), games_tab.load_trending_data, lambda path: [(INFO, "Info (Trending): Loaded 1 trending Itch.io games.")], id="trending-loaded"),
    pytest.param(a_file("itchio_trending.json", []), games_tab.load_trending_data, lambda path: [(INFO, "Info (Trending): itchio_trending.json was empty.")], id="trending-an-empty-file"),
    pytest.param(a_file("giveaways.json", GIVEAWAYS), games_tab.load_giveaways_data, lambda path: [(INFO, "Info (Giveaways): Loaded 2 giveaways.")], id="giveaways-loaded"),
    pytest.param(a_repository_that_cannot_be_read("giveaways_repo"), games_tab.load_giveaways_data, lambda path: [(ERROR, "Error (Giveaways): KeyError: 'title'")], id="giveaways-unreadable"),
    pytest.param(a_tracker_file_that_cannot_be_read, lambda: games_tab._tracker_frame("eshop_jp"), lambda path: [(ERROR, "Error (eShop JP tracker, eshop_jp_deals.json): KeyError: 'title'")], id="a-tracker-file-unreadable"),
]


@pytest.mark.parametrize(("prepare", "load", "expected"), LINES)
def test_every_line_goes_out_through_the_logger_at_the_level_of_its_word(prepare, load, expected, sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    prepare(monkeypatch, sources)

    said, _ = say.what_was_said(games_tab, load, caplog, capsys)

    assert said.lines == expected(lambda name: str(sources / name))
    assert said.printed == []  # the console of the dashboard's process gets none of it


def test_a_bundle_file_that_is_not_json_names_the_file_and_the_class(sources: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The line keeps ``error_text``: the class of the error, then what the ``json`` module says of the file (its words are not asserted).

    Since T-436 the shape of the file is looked at before pandas reads it, so the ``json`` module is the one that refuses it, and the class it names is its own.
    """
    (sources / "bundles.json").write_text("{not json", encoding="utf-8")

    said, _ = say.what_was_said(games_tab, games_tab.load_bundles_data, caplog, capsys)

    def path(name: str) -> str:
        return str(sources / name)

    (level, line), *rest = said.lines
    assert level == ERROR and line.startswith(f"Error (Bundles): Could not decode JSON from {path('bundles.json')}. Error: JSONDecodeError: ")
    assert rest == no_bundle_file(path)[1:]  # the two files that are not there, and the load that found nothing
    assert said.printed == []


# --- The text of the files through the cache of the dashboard (T-180) ---
# Since T-436 the loader of the packs and the one of trending read the text of a file before pandas makes a table of it, to look at
# its shape. They read it by themselves (``Path.read_text``), which is the uncached read T-180 put in common: every load of the
# tab went to the disk for it again. They read through the cache of the dashboard now, as the other loaders do.


def test_the_packs_and_trending_read_the_text_of_their_files_through_the_cache(sources: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two loads of a file that did not change: one read of the disk, and the tables are those of the text read."""
    others = {
        # The addresses are made up for these tests
        "humblebundles.json": [{"title": "Humble choice", "link": "https://example.invalid/h1", "price": 1.0, "end_date": "2026-12-11T14:05:39.862597+00:00", "games": ["A", "B"]}],
        "ggdeals_bundles.json": [{"title": "GG bundle", "link": "https://example.invalid/g1", "store": "GG.deals", "price": 2.0, "currency": "EUR", "items_count": 3, "games": ["A"]}],
    }
    a_file("bundles.json", BUNDLES)(monkeypatch, sources)
    a_file("itchio_trending.json", TRENDING)(monkeypatch, sources)
    for name, rows in others.items():
        a_file(name, rows)(monkeypatch, sources)
    reads: list[Path] = []
    real = Path.read_text

    def counting(self: Path, *args, **kwargs) -> str:
        reads.append(self)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting)  # the reads that reached the disk

    for _ in range(2):
        games_tab.load_bundles_data()
        games_tab.load_trending_data()

    assert sorted(path.name for path in reads) == sorted(BUNDLE_FILES + ("itchio_trending.json",))  # one read per file
    assert len(games_tab.ALL_GAMES_DATA["bundles"]) == 4 and len(games_tab.ALL_GAMES_DATA["trending"]) == 1
    assert games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is True and games_tab.DATA_LOADED_SUCCESSFULLY["trending"] is True


# --- A file that is not a list of records (T-436) ---
# Every ETL of the tab writes a JSON array of objects, ``[]`` when a run found nothing. Something else in the file used to
# become a table: an object gave a row of N/A, a list of scalars as many, and a list of empty things was called an empty file.

NOT_A_LIST_OF_RECORDS = [
    pytest.param({"error": "the page changed"}, id="an object"),
    pytest.param({"title": ["Alpha", "Beta"], "link": ["https://example.invalid/1", "https://example.invalid/2"]}, id="an object of lists"),  # the addresses are made up for these tests
    pytest.param(["Alpha", "Beta"], id="a list of scalars"),
    pytest.param([None, None], id="a list of empty things"),
    pytest.param([{}, {}], id="a list of empty records"),
]

THE_FOUR_SOURCES = [
    pytest.param(games_tab.load_deals_data, "deals.json", "deals", lambda path: [(ERROR, "Error (Deals): deals.json is not a list of records as games_get_deals.py writes it; nothing was loaded from it.")], id="deals"),
    pytest.param(games_tab.load_giveaways_data, "giveaways.json", "giveaways", lambda path: [(ERROR, "Error (Giveaways): giveaways.json is not a list of records as games_get_deals.py writes it; nothing was loaded from it.")], id="giveaways"),
    pytest.param(games_tab.load_bundles_data, "bundles.json", "bundles", lambda path: [(ERROR, f"Error (Bundles): {path('bundles.json')} is not a list of records as its ETL writes it; nothing was loaded from it."), *no_bundle_file(path)[1:]], id="bundles"),
    pytest.param(games_tab.load_trending_data, "itchio_trending.json", "trending", lambda path: [(ERROR, f"Error (Trending): {path('itchio_trending.json')} is not a list of records as games_get_itchio_trending.py writes it; nothing was loaded from it.")], id="trending"),
]


@pytest.mark.parametrize("held", NOT_A_LIST_OF_RECORDS)
@pytest.mark.parametrize(("load", "file", "source", "expected"), THE_FOUR_SOURCES)
def test_a_file_that_is_not_a_list_of_records_is_one_line_and_no_table(held, load, file: str, source: str, expected, sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The level is the one of a file whose JSON could not be decoded, the frame is the one of an empty file, and the source counts as not loaded."""
    a_file(file, held)(monkeypatch, sources)

    said, _ = say.what_was_said(games_tab, load, caplog, capsys)

    assert said.lines == expected(lambda name: str(sources / name))
    assert games_tab.ALL_GAMES_DATA[source].empty
    assert games_tab.DATA_LOADED_SUCCESSFULLY[source] is False
    assert said.printed == []


def test_a_bundle_file_that_is_not_a_list_of_records_leaves_the_other_files_their_rows(sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """One file of the three is wrong: its one line is written, and the loader goes on with the two others, as it does for a file it cannot decode."""
    a_file("bundles.json", {"title": ["Alpha"], "link": ["https://example.invalid/1"]})(monkeypatch, sources)
    # The two other files hold their records, as their ETLs write them; the addresses are made up for these tests
    others = {
        "humblebundles.json": [{"title": "Humble choice", "link": "https://example.invalid/h1", "price": 1.0, "end_date": "2026-12-11T14:05:39.862597+00:00", "games": ["A", "B"]}],
        "ggdeals_bundles.json": [{"title": "GG bundle", "link": "https://example.invalid/g1", "store": "GG.deals", "price": 2.0, "currency": "EUR", "items_count": 3, "games": ["A"]}],
    }
    for name, rows in others.items():
        (sources / name).write_text(json.dumps(rows), encoding="utf-8")

    said, _ = say.what_was_said(games_tab, games_tab.load_bundles_data, caplog, capsys)

    def path(name: str) -> str:
        return str(sources / name)

    assert said.lines == [
        (ERROR, f"Error (Bundles): {path('bundles.json')} is not a list of records as its ETL writes it; nothing was loaded from it."),
        (INFO, "Info (Bundles): Loaded 1 bundles from humblebundles.json."),
        (INFO, "Info (Bundles): Loaded 1 bundles from ggdeals_bundles.json."),
        (INFO, "Info (Bundles): Combined total of 2 bundles."),
    ]
    assert sorted(games_tab.ALL_GAMES_DATA["bundles"]["title"]) == ["GG bundle", "Humble choice"]
    assert games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is True
    assert said.printed == []


def _prefixes(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The level of each line and the word it opens with (``Error (Deals)``): the four loaders, with no file under the directory of the test."""
    return [(level, text.split(":")[0]) for level, text in lines]


# The four loaders, with no file under the directory of the test and no key: for the packs a warning for each file whose ETL needs no key, the one of GG.deals at DEBUG and not as a warning (T-478), and the one that closes the load
NOTHING_FOUND = [(ERROR, "Error (Deals)"), (ERROR, "Error (Giveaways)"), (WARNING, "Warning (Bundles)"), (WARNING, "Warning (Bundles)"), (DEBUG, "Bundles"), (WARNING, "Warning (Bundles)"), (WARNING, "Warning (Trending)")]


def test_the_line_of_the_whole_load_goes_out_at_debug(sources: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """"Attempted to load all games data." begins with no word: DEBUG."""
    said, _ = say.what_was_said(games_tab, games_tab.load_all_games_data, caplog, capsys)

    assert _prefixes(said.lines[:-1]) == NOTHING_FOUND
    assert said.lines[-1] == (DEBUG, "Attempted to load all games data.")
    assert said.printed == []


def test_the_lines_of_the_standalone_app_go_out_at_debug(sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """``build_test_app`` says of every source what it found, and which file to check when nothing was loaded: DEBUG, through the logger."""
    monkeypatch.setattr(games_tab, "DATA_BASE_PATH", f"{sources}/")  # the prefix of the files it names: the directory of the test
    found = "Games Test: Data for '{}' not loaded or empty - 0 records."
    check = "  Check if"

    said, _ = say.what_was_said(games_tab, games_tab.build_test_app, caplog, capsys)

    assert _prefixes(said.lines[: len(NOTHING_FOUND)]) == NOTHING_FOUND  # it loads everything first
    one_load = said.lines[: len(NOTHING_FOUND) + 1]
    assert one_load[-1] == (DEBUG, "Attempted to load all games data.")
    assert said.lines[len(one_load) : -len(one_load)] == [
        (DEBUG, found.format("deals")),
        (DEBUG, f"{check} {sources}/deals.json exists and is valid."),
        (DEBUG, found.format("giveaways")),
        (DEBUG, f"{check} {sources}/giveaways.json exists and is valid."),
        (DEBUG, found.format("bundles")),
        (DEBUG, f"{check} {sources}/bundles.json, humblebundles.json and ggdeals_bundles.json exists and is valid."),
        (DEBUG, found.format("trending")),
        (DEBUG, f"{check} {sources}/itchio_trending.json exists and is valid."),
    ]
    assert said.lines[-len(one_load) :] == one_load  # the layout it builds loads everything again, as on every visit of the tab
    assert said.printed == []


# --- The file of GG.deals without its key (T-478) ---
# The ETL of the GG.deals bundles reads the site only with a key the user opts into, and writes no file without it: it says
# so and ends. On every start of the dashboard without the key the loader of the packs then warned that the file was not
# there. The tab asks for the key as the ETL does, by its variable in the environment, and names the variable as the ETL does.
# The line goes out at DEBUG and does not begin with "Warning": a reader of the log counts the lines that do, and this one is no loss.

A_KEY_MADE_UP = "a-word-that-opens-nothing"  # made up for these tests: it is set for one test and never leaves this file
THE_CLOSING_LINE = "Warning (Bundles): No bundle files found or processed."


def test_without_the_key_the_missing_gg_deals_file_is_said_at_debug_and_the_other_two_warn(sources: Path, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """No file and no key: the two files whose ETLs need no key warn, the one of GG.deals is said at DEBUG with its cause and not as a warning, and the line that closes the load is the same."""
    said, _ = say.what_was_said(games_tab, games_tab.load_bundles_data, caplog, capsys)

    def path(name: str) -> str:
        return str(sources / name)

    assert [line for level, line in said.lines if level == WARNING] == [not_found("Bundles", "bundles.json", path)[1], not_found("Bundles", "humblebundles.json", path)[1], THE_CLOSING_LINE]
    said_at_debug = no_key_no_file("ggdeals_bundles.json", path)[1]
    assert [line for level, line in said.lines if level == DEBUG] == [said_at_debug]
    assert not said_at_debug.startswith("Warning") and all(level == WARNING for level, line in said.lines if line.startswith("Warning"))  # a reader of the log counts the lines that do
    assert [line for _, line in said.lines] == [not_found("Bundles", "bundles.json", path)[1], not_found("Bundles", "humblebundles.json", path)[1], said_at_debug, THE_CLOSING_LINE]  # in the order of the loader
    assert said.printed == []


def test_with_the_key_the_missing_gg_deals_file_warns_like_the_other_two(sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """With the key set the file is expected: its absence warns as it did before T-478, and the load closes as before."""
    monkeypatch.setenv("GGDEALS_API_KEY", A_KEY_MADE_UP)

    said, _ = say.what_was_said(games_tab, games_tab.load_bundles_data, caplog, capsys)

    def path(name: str) -> str:
        return str(sources / name)

    assert said.lines == [not_found("Bundles", name, path) for name in BUNDLE_FILES] + [(WARNING, THE_CLOSING_LINE)]
    assert said.printed == []


def test_with_the_key_a_file_that_is_there_is_read_as_without_it(sources: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The key moves one line, the one of a file that is not there: a file that is there is read, and said, the same."""
    monkeypatch.setenv("GGDEALS_API_KEY", A_KEY_MADE_UP)
    the_three_files(monkeypatch, sources)

    said, _ = say.what_was_said(games_tab, games_tab.load_bundles_data, caplog, capsys)

    assert said.lines == [
        (INFO, "Info (Bundles): Loaded 2 bundles from bundles.json."),
        (INFO, "Info (Bundles): Loaded 1 bundles from humblebundles.json."),
        (INFO, "Info (Bundles): Loaded 1 bundles from ggdeals_bundles.json."),
        (INFO, "Info (Bundles): Combined total of 4 bundles."),
    ]
    assert len(games_tab.ALL_GAMES_DATA["bundles"]) == 4 and games_tab.DATA_LOADED_SUCCESSFULLY["bundles"] is True
    assert said.printed == []


def test_the_tab_names_the_variable_the_etl_of_the_bundles_reads() -> None:
    """The dashboard imports no ETL: the name is kept in the tab, and this pins it to the one the ETL reads."""
    from src.etl.games import games_get_ggdeals_bundles as ggdeals

    assert (games_tab.GGDEALS_ENV_KEY, ggdeals.ENV_KEY) == ("GGDEALS_API_KEY", "GGDEALS_API_KEY")


# --- The module itself ---


def test_the_module_takes_a_logger_of_its_own_and_prints_nothing() -> None:
    """``logger = get_logger(__name__)`` at the module level, the way every module of the dashboard takes one, and no call to ``print`` is left.

    The source is read as a tree, so the block under ``__main__``, which no test can run, is read too.
    """
    tree = ast.parse(Path(games_tab.__file__).read_text(encoding="utf-8"))

    taken = [node.value for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "logger" for target in node.targets)]
    assert len(taken) == 1 and ast.unparse(taken[0]) == "get_logger(__name__)"
    assert games_tab.logger is logging.getLogger(games_tab.__name__)
    printed_at = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"]
    assert printed_at == []
