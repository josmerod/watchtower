"""The error lines of the dashboard's own app, of Learning, Games, Markets, Security, of the saved items and of three utility modules name the TYPE of a failed request and never its message (T-410, point 4).

Read as in ``test_log_types_alerts``: every handler is made to fail twice, with a request error and with a local
error, and both sides are read, what the module's logger wrote (``caplog``) and what the handler returned or
printed to the console. The first names the type and holds neither the address nor the key; the second keeps its
message.

``app.py`` has four lines: the watch of the slow renders, the fallback of ``/health`` and of ``/metrics`` (the
error goes into the JSON), and the cards of the header. The loaders of Learning and of Games log through the logger
of their module (T-422); two of Games catch ``ValueError`` only, so they are met with a failure of that class that
carries the request error's message. The four lines of Games that say a file is not a list of records (T-436) carry no
error: each is met with a file that holds what the failed request said where its records should be, and what is read
of the line is that it never quotes it. Five lines printed a traceback without naming their exception (Mi cartera
twice, the star of the saved items, the filter of the CVEs, the watch): each handler takes one, keeps its words and
carries the frames of ``error_frames``. Two files are read behind a handler of ``(OSError, ValueError)``: the
changelog and the CVEs of NVD, both at WARNING, which stays their level. No handler of this unit prints: the console
is still read, and a line there that quotes the error fails.

The callbacks are called the way the browser calls them, POST /_dash-update-component through Flask's test client:
those of the tabs on a bare Dash app, the cards of the header on the dashboard's own app. The watch is run in the
test's own thread, behind a stop flag that lets one round go by. Fixtures only: nothing under data/ is read or
written (the files a handler needs are written under the directory of the test), and the address of the request
error is built from a host that resolves to nothing and a key that was made up for these tests.
"""

import ast
import json
import logging
from pathlib import Path
from types import ModuleType

import pandas as pd
import pytest

from src.web.dashboard import app as app_module, deduplication_utils, search_utils, trend_utils
from src.web.dashboard.components import changelog_modal, courses_tab, games_tab, markets_tab, saved_items, security_tab
from Tests.web.dashboard import log_types_support as say


@pytest.fixture(autouse=True)
def the_tables_stay_as_they_were(monkeypatch: pytest.MonkeyPatch) -> None:
    """A loader writes what it read, or that it read nothing, into two dictionaries of its module: the test's load leaves the real ones as they were."""
    for module, names in ((courses_tab, ("ALL_COURSES_DATA", "COURSES_DATA_LOADED")), (games_tab, ("ALL_GAMES_DATA", "DATA_LOADED_SUCCESSFULLY"))):
        for name in names:
            monkeypatch.setattr(module, name, dict(getattr(module, name)))


# --- The dashboard's own app: the watch, the two routes, the cards of the header ---


class OneRound:
    """A stop flag that lets one round of the watch go by and then says stop, so that the loop ends in the test's own thread."""

    def __init__(self) -> None:
        self.waits = 0

    def wait(self, interval: float) -> bool:
        self.waits += 1
        return self.waits > 1


def a_round_of_the_watch_that_fails(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    monkeypatch.setattr(app_module, "_render_watchdog_stop", OneRound())
    monkeypatch.setattr(app_module, "_write_stacks_of_slow_renders", say.refuse(error))


# The strip of the header is open: its cards are read when it opens (T-322).
SUMMARY_OPEN = {"ops-summary-collapse.is_open": True}

APP = [
    say.direct("app:669", app_module, lambda: app_module._watch_slow_renders(0), fail=a_round_of_the_watch_that_fails, frames=True),
    # A route has no logger line for its failure: the error goes into the JSON it answers.
    say.direct("app:726", app_module, lambda: app_module.server.test_client().get("/health").get_json(), broken=("health_monitor",), page=True),
    say.direct("app:765", app_module, lambda: app_module.server.test_client().get("/metrics").get_json(), broken=("health_monitor",), page=True),
    say.fired_on("app:919", app_module, app_module.app, "ops-summary-cards.children", SUMMARY_OPEN, "ops-summary-collapse.is_open", broken=("health_monitor",), page=True),
]


# --- Learning: the six loaders, and the three controllers ---


def files_that_pandas_cannot_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The files of the tab are there, and pandas cannot read the first of them (its empty frame is still what the loader fills in)."""
    monkeypatch.setattr(courses_tab, "file_exists", lambda path: True)
    monkeypatch.setattr(courses_tab, "pd", say.Broken(error, {"DataFrame": pd.DataFrame}))


MS_CERTS = courses_tab.MS_CREDENTIAL_KINDS["certs"]  # the first table of Microsoft: its id prefix is that of its search box
MS_CERTS_ACTIVATE = f"{MS_CERTS['search_id']}-activate"

LEARNING = [
    *[
        say.direct(f"courses:{line}", courses_tab, loader, fail=files_that_pandas_cannot_read, log=True)
        for line, loader in (
            (141, courses_tab.load_coursera_data),
            (214, courses_tab.load_udemy_data),
            (303, courses_tab.load_ms_applied_skills_data),
            (331, courses_tab.load_aws_skill_builder_data),
            (359, courses_tab.load_gcp_skills_boost_data),
            (416, courses_tab.load_linkedin_learning_data),
        )
    ],
    # A subtab asked for as its first opening asks: its activate store is marked, its page store is empty.
    say.fired("courses:1313", courses_tab, courses_tab.register_courses_callbacks, "courses-global-results.children", {"courses-global-activate.data": 1}, "courses-global-activate.data", through="courses-global-activate", names=("_unified_view",), log=True, page=True),
    say.fired("courses:1351", courses_tab, courses_tab.register_courses_callbacks, "coursera-table-container.children", {"coursera-activate.data": 1}, "coursera-activate.data", through="coursera-activate", names=("_frame_view",), log=True, page=True),
    say.fired("courses:1387", courses_tab, courses_tab.register_courses_callbacks, f"{MS_CERTS['table_id']}.children", {f"{MS_CERTS_ACTIVATE}.data": 1}, f"{MS_CERTS_ACTIVATE}.data", through=MS_CERTS_ACTIVATE, names=("split_ms_credentials",), log=True, page=True),
]


# --- Games: the four loaders and a file of a tracker ---


# The files the four loaders read
GAME_FILES = ("deals.json", "giveaways.json", "bundles.json", "humblebundles.json", "ggdeals_bundles.json", "itchio_trending.json")


def game_files_under(monkeypatch: pytest.MonkeyPatch, workdir: Path) -> None:
    """Every file of the tab is under the directory of the test: the loaders read the text of a file before pandas gets it (T-436)."""
    monkeypatch.setattr(games_tab, "get_data_path", lambda domain, name: str(workdir / name))
    for source in ("deals", "giveaways"):
        monkeypatch.setattr(games_tab, f"{source}_repo", games_tab.GamesRepository(str(workdir / f"{source}.json")))


def game_files_that_pandas_cannot_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The files of the tab are under the directory of the test and hold nothing, and pandas cannot read them (its empty frame is still what the loader fills in)."""
    game_files_under(monkeypatch, workdir)
    for name in GAME_FILES:
        (workdir / name).write_text("[]", encoding="utf-8")
    monkeypatch.setattr(games_tab, "pd", say.Broken(error, {"DataFrame": pd.DataFrame}))


def game_files_that_are_not_lists_of_records(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The files of the tab are under the directory of the test, and four of them hold what the failed request said where their records should be.

    One shape each, the ones no ETL of the tab writes (T-436): an object, a list of scalars, an object of lists, a list of empty things.
    """
    game_files_under(monkeypatch, workdir)
    said = str(error)
    for name, held in (("deals.json", {"error": said}), ("giveaways.json", [said]), ("bundles.json", {"title": [said], "link": [said]}), ("itchio_trending.json", [None, said])):
        (workdir / name).write_text(json.dumps(held), encoding="utf-8")


def a_tracker_file_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The file of a tracker of prices is there, and reading it fails."""
    monkeypatch.setitem(games_tab.GAME_TRACKERS["eshop_jp"], "repos", {"eshop_jp_deals.json": say.Broken(error, {"is_available": lambda: True})})


def a_tracker_file_whose_being_there_cannot_be_told(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The repository of a tracker of prices fails before its file is read: even ``is_available`` raises."""
    monkeypatch.setitem(games_tab.GAME_TRACKERS["eshop_jp"], "repos", {"eshop_jp_deals.json": say.Broken(error)})


GAMES = [
    # The ids name the line of each handler on the branch this was written on; they were moved to where T-436 left them.
    say.direct("games:345", games_tab, games_tab.load_deals_data, broken=("deals_repo",), log=True),
    say.direct("games:447", games_tab, games_tab.load_bundles_data, fail=game_files_that_pandas_cannot_read, as_type=ValueError, log=True),
    say.direct("games:449", games_tab, games_tab.load_bundles_data, fail=game_files_that_pandas_cannot_read, log=True),
    say.direct("games:512", games_tab, games_tab.load_trending_data, fail=game_files_that_pandas_cannot_read, as_type=ValueError, log=True),
    say.direct("games:517", games_tab, games_tab.load_trending_data, fail=game_files_that_pandas_cannot_read, log=True),
    say.direct("games:600", games_tab, games_tab.load_giveaways_data, broken=("giveaways_repo",), log=True),
    say.direct("games:990", games_tab, lambda: games_tab._tracker_frame("eshop_jp"), fail=a_tracker_file_that_cannot_be_read, log=True),
    # Asked inside the same try since T-422: a repository that fails before its file is read reaches the same line.
    say.direct("games:990-unavailable", games_tab, lambda: games_tab._tracker_frame("eshop_jp"), fail=a_tracker_file_whose_being_there_cannot_be_told, log=True),
    # The four lines that say a file is not a list of records carry no error (T-436), so no type is named in them: what is read of them is
    # that they never quote what the file holds. Their ids name their line on the branch: they have none on main.
    *[
        say.direct(f"games:{line}", games_tab, loader, fail=game_files_that_are_not_lists_of_records)
        for line, loader in ((277, games_tab.load_deals_data), (375, games_tab.load_bundles_data), (506, games_tab.load_trending_data), (578, games_tab.load_giveaways_data))
    ],
]


# --- Markets: the store of Mi cartera and its table ---

# The answer of the browser to a click on the add button of Mi cartera, slot by slot in the order of the callback:
# the delete buttons of the table are an ALL input, the list of every one of them.
PORTFOLIO_ASK = [say.entry(markets_tab.PORTFOLIO_ADD_BTN_ID, "n_clicks", 1), []]

MARKETS = [
    # The answers carry a fixed text (the log of the dashboard is where to look), so the line is read in the log alone.
    say.fired("markets:543", markets_tab, markets_tab.register_markets_callbacks, f"{markets_tab.PORTFOLIO_STORE_ID}.data", changed=f"{markets_tab.PORTFOLIO_ADD_BTN_ID}.n_clicks", inputs=PORTFOLIO_ASK, through=markets_tab.PORTFOLIO_ADD_BTN_ID, broken=("portfolio",), frames=True),
    say.fired("markets:563", markets_tab, markets_tab.register_markets_callbacks, f"{markets_tab.PORTFOLIO_TABLE_ID}.children", {f"{markets_tab.PORTFOLIO_STORE_ID}.data": []}, through=markets_tab.PORTFOLIO_STORE_ID, broken=("portfolio",), frames=True),
]


# --- The saved items: the star ---

SAVED_ITEMS = [
    # The star answers a tuple of no_update: the line is read in the log alone.
    say.direct("saved_items:186", saved_items, lambda: saved_items.toggle_response("abc"), names=("lookup_candidate",), frames=True),
]


# --- Security: the file of NVD, and the filter of the CVEs ---


def an_nvd_file_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The file of NVD is under the directory of the test, and reading it fails."""
    nvd = workdir / "data" / security_tab.NVD_DATA_FILE
    nvd.parent.mkdir(parents=True)
    nvd.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(security_tab, "get_project_root", lambda: workdir)
    monkeypatch.setattr(security_tab, "read_text", say.refuse(error))


SECURITY = [
    say.direct("security:347", security_tab, security_tab._load_cves, fail=an_nvd_file_that_cannot_be_read, as_type=OSError, level=logging.WARNING, log=True),
    say.fired("security:540", security_tab, security_tab.register_security_callbacks, "security-cve-results.children", {"security-cve-severity.value": "high"}, names=("_load_cves",), frames=True),
]


# --- The changelog of the header ---

CHANGELOG = [
    # The path of the real file is built, and never opened: reading it is what fails.
    say.direct("changelog_modal:59", changelog_modal, changelog_modal.load_changelog, names=("read_text",), as_type=OSError, level=logging.WARNING, log=True),
]


# --- Three utility modules: a data file, a highlight, the trends ---


def trends_that_cannot_be_opened(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The trends are under the directory of the test, and opening the file fails."""
    trends = workdir.joinpath("analytics", "trends", "latest_trends.json")
    trends.parent.mkdir(parents=True)
    trends.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(trend_utils, "get_data_path", lambda *parts: str(workdir.joinpath(*parts)))
    monkeypatch.setattr(trend_utils, "open", say.refuse(error), raising=False)  # the module's own name, not the built-in


def a_file_that_cannot_be_opened(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The module's own ``open`` (the name it is called by there, not the built-in everywhere) fails: no file is opened."""
    monkeypatch.setattr(deduplication_utils, "open", say.refuse(error), raising=False)


UTILITIES = [
    say.direct("deduplication_utils:275", deduplication_utils, lambda: deduplication_utils.load_and_filter_data("a_file.json"), fail=a_file_that_cannot_be_opened, log=True),
    say.direct("search_utils:59", search_utils, lambda: search_utils.highlight_matches("a text", "a"), broken=("re",), level=logging.WARNING, log=True),
    say.direct("trend_utils:24", trend_utils, trend_utils.load_latest_trends, fail=trends_that_cannot_be_opened, log=True),
]

CASES = [*APP, *LEARNING, *GAMES, *MARKETS, *SAVED_ITEMS, *SECURITY, *CHANGELOG, *UTILITIES]


@pytest.mark.parametrize("kind", say.KINDS)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_the_line_names_the_type_and_never_the_address(case: say.Case, kind: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    said, _ = say.check(case, kind, monkeypatch, caplog, capsys, tmp_path)

    assert said.printed == []  # since T-422 no handler of this unit says an error on the console


def test_the_check_sees_a_console_line_that_still_quotes_the_error(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """No handler of this unit prints any more: the console is still read as the log is, and a line that quotes the error fails."""
    printed = ModuleType("a_loader_that_quotes")
    said, _ = say.what_was_said(printed, lambda: print(f"Error (Deals): {say.request_error()}"), caplog, capsys)
    with pytest.raises(AssertionError, match="the address of the request is in"):
        say.assert_named(said, "request", printed=True)
    said, _ = say.what_was_said(printed, lambda: print("Error (Deals): KeyError: 'title'"), caplog, capsys)  # what error_text says of the local error
    say.assert_named(said, "local", printed=True)  # a local error keeps its message
    said, _ = say.what_was_said(printed, lambda: print("Error (Deals): nothing is named"), caplog, capsys)
    with pytest.raises(AssertionError, match="the console does not name the type"):
        say.assert_named(said, "request", printed=True)


def test_the_app_prints_nothing_and_its_main_block_speaks_at_debug() -> None:
    """T-454: the three ``print`` of the block under ``__main__`` are DEBUG lines of the app's logger.

    The block cannot be run by a test (it starts the server): the source is read as a tree, as the module of Games is for its own.
    """
    tree = ast.parse(Path(app_module.__file__).read_text(encoding="utf-8"))

    printed = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print"]
    assert printed == []

    block = next(node for node in tree.body if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'")
    said = [(ast.unparse(node.func), ast.unparse(node.args[0])) for node in ast.walk(block) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "logger"]
    assert said == [
        ("logger.debug", "'Verifying data loaded for Watchtower Dashboard:'"),
        ("logger.debug", "'Shortcuts data loaded successfully.'"),
        ("logger.debug", "'Shortcuts data might be missing.'"),
    ]
