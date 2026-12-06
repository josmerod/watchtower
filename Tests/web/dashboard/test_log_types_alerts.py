"""The error lines of Notifications, Knowledge Garden, Scavenging and Feeds name the TYPE of a failed request and never its message (T-410, point 4).

The catch-all handler of a callback does not only log: it hands ``dbc.Alert(f"Error ...: {e}")`` back to the
browser, so the message is painted on the page. The message of a failed request repeats the whole address that
was asked for, and an address can carry a key. Every handler here is made to fail twice, once with a request
error and once with a local error, and both sides are read: what the module's logger wrote (``caplog``) and
what the handler returned. The first names the type and holds neither the address nor the key; the second keeps
its message on the page.

The callbacks are called the way the browser calls them, POST /_dash-update-component on a bare Dash app through
Flask's test client, so ``dash.ctx`` is Dash's own. Fixtures only: every loader is replaced, nothing under data/
is read or written, and the address of the request error is built from a host that resolves to nothing and a key
that was made up for these tests.
"""

import logging
import types
from collections.abc import Callable
from pathlib import Path

import dash_bootstrap_components as dbc
import pytest
from dash import html

from src.web.dashboard.components import feeds_tab, knowledge_garden_tab as garden, notifications_tab, scavenging_tab, saved_items
from Tests.web.dashboard import log_types_support as say


# --- Notifications: the three handlers that quote the error ---


def a_manager_whose(method: str) -> Callable[[pytest.MonkeyPatch, BaseException, Path | None], None]:
    """Replace the manager of the tab by one whose ``method`` raises the failure from its own frame."""

    def fail(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
        class Broken:
            pass

        setattr(Broken, method, say.refuse(error))
        monkeypatch.setattr(notifications_tab, "NotificationsManager", Broken)

    return fail


NOTIFICATIONS = [
    say.direct("notifications:586", notifications_tab, notifications_tab.rules_list_content, fail=a_manager_whose("load_rules"), log=True),
    say.direct("notifications:599", notifications_tab, notifications_tab.daily_summary_content, names=("build_daily_summary",), log=True, page=True),
    # Exact: the callback that fills the rules list writes this same status line as its second output.
    say.fired("notifications:763", notifications_tab, notifications_tab.register_notifications_callbacks, "rule-save-status.children", {"rule-modal-save.n_clicks": 1}, exact=True, fail=a_manager_whose("save_rule"), page=True),
]


# --- Knowledge Garden: the star, the three controllers and the global search ---


def a_star_that_cannot_be_looked_up(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    monkeypatch.setattr(saved_items, "lookup_candidate", say.refuse(error))
    monkeypatch.setattr(saved_items, "is_saved", lambda record: False)  # the handler asks the disk again after the failure
    monkeypatch.setattr(garden, "_render_saved_subtab", lambda: html.Div("Guardados"))  # the list of the saved reads the disk too


PERIOD_TAB = next(tab_def for tab_def in garden.KNOWLEDGE_TAB_DEFINITIONS if garden._kg_has_periods(tab_def))
LIST_TAB = next(tab_def for tab_def in garden.KNOWLEDGE_TAB_DEFINITIONS if garden._kg_has_lists(tab_def))
PLAIN_TAB = next(tab_def for tab_def in garden.KNOWLEDGE_TAB_DEFINITIONS if not garden._kg_has_periods(tab_def) and not garden._kg_has_lists(tab_def))


def opening(search_id: str) -> tuple[str, dict[str, object]]:
    """The values of a request that opens a subtab for the first time: its activate store is marked, its page store is empty."""
    return f"{search_id}-activate.data", {f"{search_id}-activate.data": 1}


def controller(case_id: str, tab_def: dict, names: tuple[str, ...]) -> say.Case:
    """The server controller of a Knowledge Garden subtab: of the callbacks that write its results, the one that takes its search box."""
    search_id = garden._knowledge_search_id(tab_def)
    changed, values = opening(search_id)
    return say.fired(case_id, garden, garden.register_knowledge_garden_callbacks, f"{search_id}-results.children", values, changed, through=search_id, names=names, log=True, page=True)


KNOWLEDGE_GARDEN = [
    say.direct("knowledge_garden:829", garden, lambda: garden.toggle_saved_item({"hash": "abc", "n": 3}), fail=a_star_that_cannot_be_looked_up, frames=True),
    controller("knowledge_garden:963", PERIOD_TAB, ("_knowledge_view",)),
    controller("knowledge_garden:1250", LIST_TAB, ("_kg_stl_view",)),
    controller("knowledge_garden:1321", PLAIN_TAB, ("_knowledge_view",)),
    say.fired("knowledge_garden:1440", garden, garden.register_knowledge_garden_callbacks, "kg-global-results.children", {"kg-global-search-input.value": "go"}, names=("get_all_knowledge_data",), log=True, page=True),
]


# --- Scavenging: the discovery and the controller of a subtab ---


SCAVENGING_SEARCH = scavenging_tab._search_id(scavenging_tab.SCAVENGING_SOURCES[0]["key"])
SCAVENGING_CHANGED, SCAVENGING_VALUES = opening(SCAVENGING_SEARCH)

SCAVENGING = [
    say.direct("scavenging:317", scavenging_tab, scavenging_tab.discover_categories, names=("_resolve_source_file",), log=True),
    say.fired("scavenging:610", scavenging_tab, scavenging_tab.register_scavenging_callbacks, f"{SCAVENGING_SEARCH}-results.children", SCAVENGING_VALUES, SCAVENGING_CHANGED, names=("get_scavenging_data",), log=True, page=True),
]


# --- Feeds: the controller, the export and the global search ---


FEEDS_SEARCH = feeds_tab._search_id(feeds_tab.FEEDS_TAB_DEFINITIONS[0]["keys"])
FEEDS_CHANGED, FEEDS_VALUES = opening(FEEDS_SEARCH)
EXPORTED = {"keys": feeds_tab.FEEDS_TAB_DEFINITIONS[0]["keys"], "type": "feeds-export"}
EXPORT_CLICKED = f"{say.sid(EXPORTED)}.n_clicks"

FEEDS = [
    say.fired("feeds:441", feeds_tab, feeds_tab.register_feeds_callbacks, f"{FEEDS_SEARCH}-results.children", FEEDS_VALUES, FEEDS_CHANGED, names=("get_feeds_data",), log=True, page=True),
    # An ALL input takes, as its slot, the list of every button on screen: here the one that was clicked.
    say.fired("feeds:466", feeds_tab, feeds_tab.register_feeds_callbacks, "feeds-export-download.data", changed=EXPORT_CLICKED, inputs=[[say.entry(EXPORTED, "n_clicks", 1)]], names=("get_feeds_data",), log=True),
    say.fired("feeds:479", feeds_tab, feeds_tab.register_feeds_callbacks, "feeds-global-results.children", {"feeds-global-search-input.value": "go"}, names=("get_feeds_data",), log=True, page=True),
]

CASES = [*NOTIFICATIONS, *KNOWLEDGE_GARDEN, *SCAVENGING, *FEEDS]


@pytest.mark.parametrize("kind", say.KINDS)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_the_line_names_the_type_and_never_the_address(case: say.Case, kind: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    say.check(case, kind, monkeypatch, caplog, capsys, tmp_path)


def test_the_check_sees_a_handler_that_still_quotes_the_error(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The control of these tests: a handler that quotes the exception fails the check, on the log and on the page."""
    module = types.ModuleType("a_tab_that_still_quotes")
    logger = logging.getLogger(module.__name__)
    error = say.request_error()

    def handler() -> html.Div:
        try:
            say.refuse(error)()
        except Exception as e:
            logger.error(f"Error updating the feed: {e}")
            return html.Div(dbc.Alert(f"Error al cargar el feed: {e!s}", color="danger"))

    def printing_a_traceback() -> None:
        try:
            raise error
        except Exception:
            logger.exception("Cine: could not update the list")

    said, _ = say.what_was_said(module, handler, caplog, capsys)
    assert any("Error al cargar el feed" in text for text in said.returned)  # the page was read
    with pytest.raises(AssertionError, match="the address of the request is in"):
        say.assert_named(said, "request", log=True, page=True)

    error = say.local_error()
    said, _ = say.what_was_said(module, handler, caplog, capsys)
    with pytest.raises(AssertionError, match="the page does not name the type"):
        say.assert_named(said, "local", log=True, page=True)

    said, _ = say.what_was_said(module, printing_a_traceback, caplog, capsys)
    with pytest.raises(AssertionError, match="a record carries a traceback of its own"):
        say.assert_named(said, "request", frames=True)
