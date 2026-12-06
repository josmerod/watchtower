"""The error line of the list of alert rules carries the type of a failure and never its message.

``rules_list_content()`` draws the list when the tab is rendered and when its buttons ask for it again. A store that
cannot be read is the error state of T-386, a sentence of the tab's own. Any other failure falls to the generic branch,
whose line used to print the exception itself (``{e!s}``): the message of an exception may hold an address, so the line
names the type. Fixtures only: the manager of the tab is replaced by one that raises, and what the page draws is read
under a temp root.
"""

from typing import Any

import dash_bootstrap_components as dbc
import pytest

from src.alerts import rules_store
from src.services import watcher_events
from src.web.dashboard.components import notifications_tab as tab

MESSAGE = "the message of the failure, which may hold an address"


class _StoreGone(KeyError):
    """A failure of the project's own: the line says the class that was raised."""


@pytest.fixture(autouse=True)
def _an_empty_root(tmp_path: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever the page draws besides the list is read under a temp root: never the real ``data/``."""
    monkeypatch.setattr(rules_store, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(watcher_events, "get_project_root", lambda: str(tmp_path))


def _a_manager_that_fails(monkeypatch: pytest.MonkeyPatch, failure: type[Exception]) -> None:
    """The manager of the tab, replaced by one whose ``load_rules`` raises ``failure``: not the error of the store."""

    class Manager:
        def load_rules(self) -> list[dict]:
            raise failure(MESSAGE)

    monkeypatch.setattr(tab, "NotificationsManager", Manager)


def _texts(node: Any) -> list[str]:
    """Every string the component tree shows."""
    children = getattr(node, "children", None)
    if children is None:
        return []
    if isinstance(children, str):
        return [children]
    if isinstance(children, (list, tuple)):
        return [text for child in children for text in _texts(child)]
    return _texts(children)


@pytest.mark.parametrize(("failure", "named"), [(RuntimeError, "RuntimeError"), (_StoreGone, "_StoreGone")])
def test_the_line_names_the_type_of_the_failure_and_never_its_message(monkeypatch: pytest.MonkeyPatch, failure: type[Exception], named: str) -> None:
    """The line keeps its opening, stays an error, and says the class that was raised."""
    _a_manager_that_fails(monkeypatch, failure)

    alert = tab.rules_list_content()

    assert isinstance(alert, dbc.Alert) and alert.color == "danger"
    assert alert.children == f"Error al cargar las reglas: {named}"


def test_the_page_carries_the_type_and_never_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """The list as the page draws it: the type is on the page, the message is nowhere on it, and it does not read as «no rules»."""
    _a_manager_that_fails(monkeypatch, RuntimeError)

    texts = _texts(tab.render_notifications_tab())

    assert "Error al cargar las reglas: RuntimeError" in texts
    assert not any(MESSAGE in text for text in texts)
    assert not any(text.startswith("Todavía no hay reglas") for text in texts)
