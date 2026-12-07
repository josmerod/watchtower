"""Tests for the notifications tab functionality.

Covers the live ``NotificationsManager`` API over the shared store, the rules
list (managed rules, T-256) and the ``_get_rule_id`` helper. Tests run against a
temporary project root so no real alert state is touched.
"""

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import dash
import dash_bootstrap_components as dbc
import pytest

from src.alerts import rules_store
from src.services import watcher_events
from src.services.watcher_events import EventGroup, WatcherEventsSummary
from src.web.dashboard.components import notifications_tab
from src.web.dashboard.components.notifications_tab import (
    NotificationsManager,
    _get_rule_id,
    render_daily_summary_section,
    render_notifications_tab,
    render_rule_form,
    render_rules_list,
)
from Tests.etl.clocks import MADRID


@pytest.fixture()
def isolated_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run with the project root inside a temp directory.

    The tab reads the store every producer writes, ``rules_store.default_rules_file()``,
    under the project root the store's module resolves: that is patched here, so the
    tab reads and writes ``<tmp_path>/data/alerts/rules.json`` and never the real one.
    The working directory is sent somewhere else on purpose: it must not matter (T-255).
    """
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setattr(rules_store, "get_project_root", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture(autouse=True)
def isolated_events_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The watcher events are read under a temp root in every test: the tab draws its last-24h resumen itself (T-330)."""
    monkeypatch.setattr(watcher_events, "get_project_root", lambda: str(tmp_path))


# What the tab says of a store it cannot read (T-386): sentences of its own, the same under every hostname.
STORE_UNREADABLE = "El almacén de reglas de alerta no se puede leer ahora mismo: no se puede abrir o no contiene una lista de reglas. No se ha cambiado nada. El tipo del error está en el registro del panel."
RULE_NOT_CHANGED = "No se pudo cambiar la regla: el almacén de reglas de alerta no se puede leer ni escribir ahora mismo. No se ha cambiado nada."
CORRUPT_STORE = "{not json"  # a store cut before its first rule: neither JSON nor a list of rules


def _a_store_that_cannot_be_read(root: Path, wrecked: str) -> Path:
    """A store under ``root`` that no reader can read: ``not_json`` is the file cut, ``a_folder`` a folder where the file should be."""
    path = root / "data" / "alerts" / "rules.json"
    path.parent.mkdir(parents=True)
    if wrecked == "a_folder":
        path.mkdir()
    else:
        path.write_text(CORRUPT_STORE, encoding="utf-8")
    return path


def _what_is_in_the_store_folder(store: Path) -> dict[str, str | None]:
    """The entries of the store's folder with the text of each file (``None`` for a folder): what a reader left behind is seen here."""
    return {entry.name: entry.read_text(encoding="utf-8") if entry.is_file() else None for entry in store.parent.iterdir()}


def _app() -> dash.Dash:
    """A bare Dash app with the tab's callbacks registered, to call them the way the browser does."""
    app = dash.Dash("test-notifications", external_stylesheets=[dbc.themes.BOOTSTRAP], suppress_callback_exceptions=True)
    app.layout = dash.html.Div(id="root")
    notifications_tab.register_notifications_callbacks(app)
    return app


def _post(app: dash.Dash, component_id: str, prop: str, inputs: dict[str, Any], state: dict[str, Any] | None = None) -> Any:
    """POST to ``/_dash-update-component`` for the callback that fills ``component_id.prop``; return its payload."""
    body = {
        "output": f"{component_id}.{prop}",
        "outputs": {"id": component_id, "property": prop},
        "inputs": [{"id": key, "property": key_prop, "value": value} for key, (key_prop, value) in inputs.items()],
        "changedPropIds": [f"{key}.{key_prop}" for key, (key_prop, _) in inputs.items()][:1],
        "state": [{"id": key, "property": key_prop, "value": value} for key, (key_prop, value) in (state or {}).items()],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-500:]
    return response.get_json()["response"][component_id][prop]


LIST_INPUTS = ("reload-rules-btn", "create-rule-btn", "rule-modal-save", "rule-modal-cancel")


def _sid(ident: dict[str, Any]) -> str:
    """A pattern id as the renderer stringifies it: JSON, keys sorted, no spaces."""
    return json.dumps(ident, sort_keys=True, separators=(",", ":"))


def _action(action: str, rule_id: str) -> dict[str, str]:
    return {"type": notifications_tab.RULE_ACTION_TYPE, "action": action, "rule": rule_id}


def _confirm(rule_id: str) -> dict[str, str]:
    return {"type": notifications_tab.RULE_CONFIRM_TYPE, "rule": rule_id}


def _ask_list(app: dash.Dash, changed: list[str], screen: list[tuple[dict[str, Any], str, Any]] = (), headers: dict[str, str] | None = None) -> tuple[int, Any]:
    """POST the rules-list callback the way the browser does; return the status and ``[list, status line]``.

    ``changed`` are the ``id.prop`` keys the renderer reports: a button above the list (a literal id) or one of
    a card's (a pattern id). ``screen`` lists every pattern button on the page with its count, as the renderer
    sends them. A 204 is a callback that had nothing to change.
    """
    (callback,) = [entry for entry in app._callback_list if "rules-list-container.children" in entry["output"]]
    literals = [key.rsplit(".", 1)[0] for key in changed if not key.startswith("{")]
    inputs: list[Any] = [{"id": ident, "property": "n_clicks", "value": 1 if ident in literals else None} for ident in LIST_INPUTS]
    inputs.append([{"id": _sid(ident), "property": "submit_n_clicks", "value": count} for ident, prop, count in screen if prop == "submit_n_clicks"])
    inputs.append([{"id": _sid(ident), "property": "n_clicks", "value": count} for ident, prop, count in screen if prop == "n_clicks"])
    body = {
        "output": callback["output"],
        "outputs": [{"id": ident, "property": "children"} for ident in ("rules-list-container", "rule-save-status")],
        "inputs": inputs,
        "changedPropIds": changed,
        "state": [],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body, headers=headers or {})
    if response.status_code == 204:
        return 204, None
    assert response.status_code == 200, response.get_data(as_text=True)[-500:]
    answer = response.get_json()["response"]  # an output left as no_update is left out of the answer
    return 200, [answer.get(ident, {}).get("children") for ident in ("rules-list-container", "rule-save-status")]


def _open_rules_list_through_the_endpoint() -> Any:
    """Call the callback that redraws the rules list the way the browser does after «Actualizar reglas»."""
    return _ask_list(_app(), ["reload-rules-btn.n_clicks"])[1][0]


def _json_texts(node: Any) -> Any:
    """Yield every text a component tree serialised by the endpoint shows, holds as placeholder or title, or offers as option."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        props = node.get("props", {})
        for key in ("children", "placeholder", "title"):
            yield from _json_texts(props.get(key))
        for option in props.get("options") or []:
            if isinstance(option, dict):
                yield from _json_texts(option.get("label"))
    elif isinstance(node, list):
        for child in node:
            yield from _json_texts(child)


def test_a_rule_made_by_hand_takes_its_id_from_the_epoch_of_the_clock(isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-428: the id of a rule made by hand is ``rule_`` and the epoch of the clock: an identifier, which nothing reads as an instant.

    The epoch is taken from ``utc_now()``, a value without its zone, so it is read on the clock of the machine: the line reads
    no date. The stamps of the rule are the store's own once it is written (T-409, ``test_the_stamps_a_new_rule_is_dated_with_name_utc``).
    """
    evening = datetime(2026, 12, 6, 18, 0)
    monkeypatch.setattr(notifications_tab, "utc_now", lambda: evening)
    form = {"rule-name-input": ("value", "Una regla"), "rule-description-input": ("value", ""), "rule-is-active": ("value", True)}

    _post(_app(), "rule-save-status", "children", {"rule-modal-save": ("n_clicks", 1)}, state=form)

    assert [rule["id"] for rule in NotificationsManager().load_rules()] == [f"rule_{int(evening.timestamp())}"]


class TestGetRuleId:
    """Tests for the ``_get_rule_id`` helper."""

    def test_get_rule_id_with_object(self) -> None:
        """An object with an ``id`` attribute yields its id."""
        rule = Mock()
        rule.id = "test-id"
        assert _get_rule_id(rule) == "test-id"

    def test_get_rule_id_with_dict(self) -> None:
        """A dict with an ``id`` key yields its id."""
        rule = {"id": "test-id", "name": "Test Rule"}
        assert _get_rule_id(rule) == "test-id"

    def test_get_rule_id_with_string(self) -> None:
        """A bare id value is returned as a string."""
        assert _get_rule_id("test-id") == "test-id"

    def test_get_rule_id_empty(self) -> None:
        """A dict without ``id`` yields an empty string."""
        assert _get_rule_id({"name": "Test Rule"}) == ""

    def test_get_rule_id_object_without_id(self) -> None:
        """An object without an ``id`` attribute falls back to its string form."""
        rule = Mock(spec=[])
        # No `id` attribute -> str(rule)
        assert _get_rule_id(rule) == str(rule)


class TestNotificationsManager:
    """Tests for the live ``NotificationsManager``."""

    def test_rules_file_is_the_store_every_producer_writes(self, isolated_data_root: Path) -> None:
        """The tab reads the file the ETLs write, wherever the process was started from (T-255)."""
        manager = NotificationsManager()

        assert manager.rules_file == rules_store.default_rules_file() == isolated_data_root / "data" / "alerts" / "rules.json"
        assert not (Path.cwd() / "data").exists()  # the cwd is another folder, and nothing was resolved against it

    def test_opening_the_tab_creates_nothing(self, isolated_data_root: Path) -> None:
        """Rendering the tab and filling its rules list create no folder and no file (T-255)."""
        render_notifications_tab()

        _open_rules_list_through_the_endpoint()

        assert sorted(path.name for path in isolated_data_root.iterdir()) == ["elsewhere"]
        assert not NotificationsManager().rules_file.parent.exists()

    def test_saving_a_rule_creates_the_folder_and_the_file(self, isolated_data_root: Path) -> None:
        """The folder and the file appear with the first rule written, not before (T-255)."""
        manager = NotificationsManager()
        assert not manager.rules_file.parent.exists()

        assert manager.save_rule({"id": "rule-1", "name": "A", "active": True}) is True

        assert manager.rules_file == isolated_data_root / "data" / "alerts" / "rules.json"
        assert manager.rules_file.is_file()
        assert [rule["id"] for rule in manager.load_rules()] == ["rule-1"]

    def test_load_rules_empty_when_no_file(self, isolated_data_root: Path) -> None:
        """``load_rules`` returns an empty list when no rules file exists, and creates none."""
        manager = NotificationsManager()
        assert manager.load_rules() == []
        assert not manager.rules_file.parent.exists()

    def test_load_a_store_the_cwd_does_not_see(self, isolated_data_root: Path) -> None:
        """A store written by a producer under the project root is the one the tab shows, cwd or not."""
        rules_store.upsert_rule({"id": "price_x", "name": "Precio: X", "active": True, "auto_managed": True})

        assert [rule["id"] for rule in NotificationsManager().load_rules()] == ["price_x"]

    def test_save_and_load_rule_roundtrip(self, isolated_data_root: Path) -> None:
        """A rule in the store file is read back by the manager.

        The file is written directly, as a producer would, to exercise the read path
        that ``NotificationsManager.load_rules`` relies on.
        """
        import json

        manager = NotificationsManager()
        rule: dict[str, Any] = {
            "id": "rule-1",
            "name": "Test Rule",
            "conditions": [{"condition_type": "keyword_match", "value": "python"}],
            "active": True,
        }
        rules_file = isolated_data_root / "data" / "alerts" / "rules.json"
        rules_file.parent.mkdir(parents=True)
        rules_file.write_text(json.dumps([rule]), encoding="utf-8")

        loaded = manager.load_rules()
        assert len(loaded) == 1
        assert loaded[0]["id"] == "rule-1"
        assert loaded[0]["conditions"][0]["value"] == "python"

    def test_repo_save_rule_roundtrip(self, isolated_data_root: Path) -> None:
        """``NotificationsManager.save_rule`` persists and is readable back.

        Also covers the fresh-store case where the rules file does not exist yet.
        """
        manager = NotificationsManager()
        rule: dict[str, Any] = {"id": "rule-1", "name": "A", "active": True}
        assert manager.save_rule(rule) is True
        assert len(manager.load_rules()) == 1

    def test_repo_save_rule_updates_existing(self, isolated_data_root: Path) -> None:
        """Saving a rule with an existing id replaces it (no duplicates)."""
        manager = NotificationsManager()
        manager.save_rule({"id": "r1", "name": "original", "active": True})
        manager.save_rule({"id": "r1", "name": "updated", "active": False})

        rules = NotificationsManager().load_rules()
        assert len(rules) == 1
        assert rules[0]["name"] == "updated"

    def test_repo_delete_rule(self, isolated_data_root: Path) -> None:
        """``NotificationsManager.delete_rule`` removes a rule by id."""
        manager = NotificationsManager()
        manager.save_rule({"id": "rule-1", "name": "A"})
        assert manager.delete_rule("rule-1") is True
        assert NotificationsManager().load_rules() == []


class TestRenderFunctions:
    """Smoke tests that the render helpers build a layout without raising."""

    def test_render_notifications_tab_returns_container(self) -> None:
        """``render_notifications_tab`` returns a Dash component."""
        layout = render_notifications_tab()
        assert layout is not None

    def test_render_rules_list_empty(self) -> None:
        """``render_rules_list`` handles an empty rule list."""
        layout = render_rules_list([])
        assert layout is not None

    def test_render_rules_list_with_rules(self) -> None:
        """``render_rules_list`` renders one row per rule."""
        rules = [
            {"id": "r1", "name": "First", "active": True},
            {"id": "r2", "name": "Second", "active": False},
        ]
        layout = render_rules_list(rules)
        assert layout is not None

    def test_the_tab_draws_the_rules_of_the_store_and_the_resumen(self, isolated_data_root: Path) -> None:
        """T-330: both sections come with the layout instead of arriving in a request per opening."""
        NotificationsManager().save_rule({"id": "r1", "name": "Regla de prueba", "active": True})

        by_id = {node.id: node for node in _iter_components(render_notifications_tab()) if isinstance(getattr(node, "id", None), str)}

        assert "Regla de prueba" in list(_iter_text(by_id["rules-list-container"]))
        assert any(text.startswith("Sin eventos en las últimas 24 h") for text in _iter_text(by_id["daily-summary-container"]))

    def test_no_callback_of_the_tab_fires_on_load(self) -> None:
        """T-330: a callback firing on mount asked for the list it had just drawn, one request per opening."""
        assert all(entry["prevent_initial_call"] is True for entry in _app()._callback_list)

    @pytest.mark.parametrize(("wrecked", "error_type"), [("not_json", "RulesStoreCorrupt"), ("a_folder", "RulesStoreUnreadable")])
    def test_the_tab_still_renders_when_the_store_cannot_be_read(self, isolated_data_root: Path, caplog: pytest.LogCaptureFixture, wrecked: str, error_type: str) -> None:
        """T-386: a store that cannot be read is an error state of the tab, one sentence of the tab's own; the rest of the tab is drawn."""
        store = _a_store_that_cannot_be_read(isolated_data_root, wrecked)

        with caplog.at_level(logging.ERROR, logger="src.web.dashboard.components.notifications_tab"):
            texts = list(_iter_text(render_notifications_tab()))

        assert "🔔 Reglas de alerta" in texts  # the tab is drawn
        assert any(text.startswith("Sin eventos en las últimas 24 h") for text in texts)
        assert STORE_UNREADABLE in texts
        assert not any(text.startswith("Todavía no hay reglas") for text in texts)  # a store that cannot be read does not read as «no rules»
        assert not any("alert-rule store" in text or "JSONDecodeError" in text or "PermissionError" in text for text in texts)  # and never carries the text of the error
        assert error_type in caplog.text  # the log keeps the type of the error
        assert _what_is_in_the_store_folder(store) == {"rules.json": None if wrecked == "a_folder" else CORRUPT_STORE}  # nothing was written over it nor next to it

    def test_the_resumen_still_renders_when_the_events_cannot_be_read(self, isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_: Any, **__: Any) -> WatcherEventsSummary:
            raise RuntimeError("sin eventos")

        monkeypatch.setattr(notifications_tab, "build_daily_summary", broken)

        assert "Error al cargar el resumen diario: RuntimeError: sin eventos" in list(_iter_text(render_notifications_tab()))  # the type and, for a local error, the message (T-410)


def _iter_text(component: Any) -> Any:
    """Yield every text string in a Dash component tree."""
    if isinstance(component, str):
        yield component
        return
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_text(child)
    else:
        yield from _iter_text(children)


class TestRenderSeverityBadge:
    """Watcher-managed rules carry a severity; the rules list surfaces it (T-052)."""

    FRESHNESS_RULE: dict[str, Any] = {
        "id": "data_freshness_t",
        "name": "Frescura: Test",
        "description": "Fuente Test sin datos desde 2026-08-26 18:00 UTC (30h)",
        "severity": "high",
        "active": True,
    }

    def test_high_severity_badge_and_message_render(self) -> None:
        """A high-severity freshness rule shows its badge and message."""
        texts = list(_iter_text(render_rules_list([self.FRESHNESS_RULE])))
        assert "Alta" in texts
        assert any("Fuente Test sin datos" in t for t in texts)
        assert any("(30h)" in t for t in texts)

    def test_medium_severity_badge(self) -> None:
        """A medium-severity rule renders a Media badge."""
        rule = {**self.FRESHNESS_RULE, "severity": "medium"}
        assert "Media" in list(_iter_text(render_rules_list([rule])))

    def test_rules_without_severity_render_without_badge(self) -> None:
        """Plain user rules keep the original rendering (no severity badge)."""
        texts = list(_iter_text(render_rules_list([{"id": "r1", "name": "Plain", "active": True}])))
        assert "Alta" not in texts
        assert "Media" not in texts
        assert "Activa" in texts

    @pytest.mark.parametrize(("severity", "label", "color"), [("high", "Alta", "danger"), ("medium", "Media", "warning"), ("critical", "Crítica", "warning")])
    def test_severity_is_spanish_and_keeps_its_raw_value_for_the_colour(self, severity: str, label: str, color: str) -> None:
        """The badge reads in Spanish; the colour still follows the raw value the producer wrote."""
        badges = [component for component in _iter_components(render_rules_list([{**self.FRESHNESS_RULE, "severity": severity}])) if type(component).__name__ == "Badge"]

        assert label in [badge.children for badge in badges]
        assert color in [badge.color for badge in badges if badge.children == label]

    def test_an_unknown_severity_shows_as_written(self) -> None:
        """A level this tab does not know is shown as the producer wrote it, upper-cased as before."""
        assert "SEVERE" in list(_iter_text(render_rules_list([{**self.FRESHNESS_RULE, "severity": "severe"}])))


def _iter_components(component: Any) -> Any:
    """Yield every component in a Dash component tree, depth first."""
    yield component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_components(child)
    elif children is not None and not isinstance(children, str):
        yield from _iter_components(children)


def _iter_buttons(component: Any) -> Any:
    """Yield ``(action, rule id, label)`` for every rule button in a Dash component tree (their ids are patterns, T-285)."""
    comp_id = getattr(component, "id", None)
    if isinstance(comp_id, dict) and comp_id.get("type") == notifications_tab.RULE_ACTION_TYPE:
        yield comp_id["action"], comp_id["rule"], "".join(_iter_text(component))
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_buttons(child)
    else:
        yield from _iter_buttons(children)


def _json_button_ids(node: Any) -> set[tuple[str, str]]:
    """The ``(action, rule id)`` of the rule Buttons in a component tree as the endpoint serialises it."""
    if isinstance(node, dict):
        props = node.get("props", {})
        ident = props.get("id")
        own = {(ident["action"], ident["rule"])} if node.get("type") == "Button" and isinstance(ident, dict) and ident.get("type") == notifications_tab.RULE_ACTION_TYPE else set()
        return own | _json_button_ids(props.get("children"))
    if isinstance(node, list):
        return set().union(*(_json_button_ids(child) for child in node)) if node else set()
    return set()


class TestRenderManagedRules:
    """A rule a producer keeps in step each cycle cannot be deleted or disabled from here (T-256).

    ``rules_store.sync_price_rules`` and its siblings recreate every managed rule on each
    cycle, so a Delete or a Disable that worked on them would be undone minutes later. The
    tab hides both buttons on ``auto_managed`` rules, says who manages them and offers
    «Pausar» instead, the one thing every producer respects (T-291).
    """

    @staticmethod
    def _managed(source: str) -> dict[str, Any]:
        rule: dict[str, Any] = {"id": f"{source}_x", "name": "Managed", "active": True, "auto_managed": True, "source": source}
        return rule

    @pytest.mark.parametrize(
        ("source", "mark"),
        [
            ("price_watch", "Gestionada por Precios"),
            ("data_freshness", "Gestionada por el vigilante de frescura"),
            ("stack_cves", "Gestionada por Security"),
            ("stack_eol", "Gestionada por Tech Radar"),
        ],
    )
    def test_managed_rule_offers_only_pausar_and_names_its_manager(self, source: str, mark: str) -> None:
        card = render_rules_list([self._managed(source)])

        texts = list(_iter_text(card))
        assert [(action, rule) for action, rule, _ in _iter_buttons(card)] == [("pause", f"{source}_x")]
        assert mark in texts
        assert "Managed" in texts  # only the buttons go: name, created line and the other badges stay
        assert any(text.startswith("Creada") for text in texts)

    def test_managed_rule_of_an_unknown_source_is_still_marked(self) -> None:
        card = render_rules_list([self._managed("a_producer_added_later")])

        assert [action for action, _, _ in _iter_buttons(card)] == ["pause"]
        assert "Gestionada automáticamente" in list(_iter_text(card))

    def test_hand_made_rule_keeps_both_buttons_and_carries_no_mark(self) -> None:
        card = render_rules_list([{"id": "rule_1", "name": "Mine", "active": True}])

        assert [(action, rule) for action, rule, _ in _iter_buttons(card)] == [("delete", "rule_1"), ("toggle", "rule_1")]
        assert "Mine" in list(_iter_text(card))
        assert not any(text.startswith("Gestionada") for text in _iter_text(card))

    def test_eliminar_asks_for_a_confirmation_that_names_the_rule(self) -> None:
        """T-285: deleting cannot be undone, so the button sits behind a dialog that names what goes."""
        (dialog,) = [node for node in _iter_components(render_rules_list([{"id": "rule_1", "name": "Mine", "active": True}])) if type(node).__name__ == "ConfirmDialogProvider"]

        assert dialog.id == {"type": notifications_tab.RULE_CONFIRM_TYPE, "rule": "rule_1"}
        assert dialog.message == "¿Eliminar la regla «Mine»? No se puede deshacer."

    def test_a_paused_managed_rule_goes_last_and_offers_reanudar(self) -> None:
        """T-291: a rule in pause reads «Pausada», goes under the heading «En pausa» and can be resumed."""
        paused = {**self._managed("price_watch"), "paused": True}
        live = {"id": "rule_1", "name": "Mine", "active": True}
        card = render_rules_list([paused, live])

        texts = list(_iter_text(card))

        assert [(action, rule) for action, rule, _ in _iter_buttons(card)] == [("delete", "rule_1"), ("toggle", "rule_1"), ("resume", "price_watch_x")]
        assert texts.index("Mine") < texts.index("En pausa") < texts.index("Pausada")

    def test_rule_flagged_as_not_managed_keeps_both_buttons(self) -> None:
        """Only ``auto_managed`` decides: a rule that says it is not managed keeps its buttons."""
        rule = {"id": "rule_1", "name": "Mine", "active": True, "auto_managed": False, "source": "price_watch"}

        assert len(list(_iter_buttons(render_rules_list([rule])))) == 2

    def test_the_list_the_tab_fills_offers_the_same_buttons(self, isolated_data_root: Path) -> None:
        """The rules list the callback builds offers the same buttons as the layout's."""
        rules_store.upsert_rule(self._managed("price_watch"))
        rules_store.upsert_rule({"id": "rule_1", "name": "Mine", "active": True})

        listed = _open_rules_list_through_the_endpoint()

        assert _json_button_ids(listed) == {("pause", "price_watch_x"), ("delete", "rule_1"), ("toggle", "rule_1")}


class TestTheButtonsAct:
    """«Eliminar», «Desactivar», «Pausar» and «Reanudar» reach the store and draw the list again (T-285, T-291)."""

    MANAGED = {"id": "price_watch_x", "name": "Precio de prueba", "active": True, "auto_managed": True, "source": "price_watch"}
    MINE = {"id": "rule_1", "name": "Mine", "active": True}

    def test_eliminar_confirmed_removes_the_rule(self, isolated_data_root: Path) -> None:
        rules_store.upsert_rule(self.MANAGED)
        rules_store.upsert_rule(self.MINE)

        status, (listed, note) = _ask_list(_app(), [f"{_sid(_confirm('rule_1'))}.submit_n_clicks"], [(_confirm("rule_1"), "submit_n_clicks", 1)])

        assert status == 200
        assert [rule["id"] for rule in NotificationsManager().load_rules()] == ["price_watch_x"]
        assert "Regla eliminada." in list(_json_texts(note))
        assert _json_button_ids(listed) == {("pause", "price_watch_x")}

    def test_a_rule_that_is_already_gone_is_said_so(self, isolated_data_root: Path) -> None:
        """Two tabs open on the same store: a second «Eliminar» finds nothing and does not fail."""
        rules_store.upsert_rule(self.MINE)
        click = [f"{_sid(_confirm('rule_1'))}.submit_n_clicks"]
        on_screen = [(_confirm("rule_1"), "submit_n_clicks", 1)]

        assert "Regla eliminada." in list(_json_texts(_ask_list(_app(), click, on_screen)[1][1]))
        status, (_, note) = _ask_list(_app(), click, on_screen)

        assert status == 200
        assert "La regla ya no estaba." in list(_json_texts(note))

    def test_desactivar_and_activar_turn_the_flag(self, isolated_data_root: Path) -> None:
        rules_store.upsert_rule(self.MINE)
        app = _app()
        click = [f"{_sid(_action('toggle', 'rule_1'))}.n_clicks"]
        on_screen = [(_action("toggle", "rule_1"), "n_clicks", 1)]

        _, (listed, note) = _ask_list(app, click, on_screen)

        assert NotificationsManager().load_rules()[0]["active"] is False
        assert "Regla desactivada." in list(_json_texts(note))
        assert "Activar" in list(_json_texts(listed)) and "Desactivada" in list(_json_texts(listed))

        _ask_list(app, click, on_screen)

        assert NotificationsManager().load_rules()[0]["active"] is True

    def test_pausar_and_reanudar_turn_the_pause(self, isolated_data_root: Path) -> None:
        rules_store.upsert_rule(self.MANAGED)
        app = _app()

        _, (listed, note) = _ask_list(app, [f"{_sid(_action('pause', 'price_watch_x'))}.n_clicks"], [(_action("pause", "price_watch_x"), "n_clicks", 1)])

        rule = NotificationsManager().load_rules()[0]
        assert rule["paused"] is True and rule["paused_at"]
        assert any("Regla en pausa" in text for text in _json_texts(note))
        assert "En pausa" in list(_json_texts(listed)) and "Pausada" in list(_json_texts(listed))
        assert _json_button_ids(listed) == {("resume", "price_watch_x")}

        _, (listed, note) = _ask_list(app, [f"{_sid(_action('resume', 'price_watch_x'))}.n_clicks"], [(_action("resume", "price_watch_x"), "n_clicks", 1)])

        rule = NotificationsManager().load_rules()[0]
        assert "paused" not in rule and "paused_at" not in rule
        assert "Regla reanudada." in list(_json_texts(note))
        assert _json_button_ids(listed) == {("pause", "price_watch_x")}

    def test_the_buttons_as_the_list_renders_them_change_nothing(self, isolated_data_root: Path) -> None:
        """Dash shows the callback its freshly inserted buttons without a count: that is not a click (T-162)."""
        rules_store.upsert_rule(self.MANAGED)
        rules_store.upsert_rule(self.MINE)
        before = rules_store.load_rules()
        inserted = [(_action("pause", "price_watch_x"), "n_clicks", None), (_confirm("rule_1"), "submit_n_clicks", None), (_action("delete", "rule_1"), "n_clicks", None), (_action("toggle", "rule_1"), "n_clicks", None)]

        status, answer = _ask_list(_app(), [f"{_sid(ident)}.{prop}" for ident, prop, _ in inserted], inserted)

        assert (status, answer) == (204, None)
        assert rules_store.load_rules() == before

    @pytest.mark.parametrize(("action", "rule_id", "prop"), [(None, "rule_1", "submit_n_clicks"), ("toggle", "rule_1", "n_clicks"), ("pause", "price_watch_x", "n_clicks"), ("resume", "price_watch_x", "n_clicks")])
    def test_an_action_meets_a_store_that_cannot_be_read(self, isolated_data_root: Path, caplog: pytest.LogCaptureFixture, action: str | None, rule_id: str, prop: str) -> None:
        """T-386: nothing reaches the disk, and the answer says so: never that the rule was gone, nor that it was changed."""
        store = _a_store_that_cannot_be_read(isolated_data_root, "not_json")
        ident = _confirm(rule_id) if action is None else _action(action, rule_id)

        with caplog.at_level(logging.ERROR, logger="src.web.dashboard.components.notifications_tab"):
            status, (listed, note) = _ask_list(_app(), [f"{_sid(ident)}.{prop}"], [(ident, prop, 1)])

        assert status == 200
        assert list(_json_texts(note)) == [RULE_NOT_CHANGED]
        assert STORE_UNREADABLE in list(_json_texts(listed))  # the list drawn after the action is the error state too
        assert "RulesStoreCorrupt" in caplog.text
        assert _what_is_in_the_store_folder(store) == {"rules.json": CORRUPT_STORE}

# What the tab said before T-248. None of it may come back on the tab, on a card, on the form or in a message.
ENGLISH_LEFT = (
    "Alert Rules",
    "Create Alert Rule",
    "Reload Rules",
    "Cancel",
    "Save Rule",
    "Rule Details",
    "Rule Name",
    "Description",
    "Enter rule name",
    "Describe what this rule monitors for",
    "Enable this rule",
    "Basic Configuration",
    "This is a simplified form",
    "No alert rules",
    "Unnamed Rule",
    "No description",
    "Created:",
    "Unknown",
    "Delete",
    "Disable",
    "Enable",
    "Active",
    "Inactive",
    "HIGH",
    "MEDIUM",
    "New Alert Rule",
    "saved successfully",
)


def _assert_no_english(texts: list[str]) -> None:
    """Fail naming the first text that still carries one of the former English strings as a whole word."""
    joined = "\n".join(texts)
    for word in ENGLISH_LEFT:
        assert re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![a-z])", joined) is None, f"English left: {word!r} in {texts}"


def _option_labels(component: Any) -> list[str]:
    """Every label a Checklist or Dropdown in a tree offers."""
    return [option["label"] for item in _iter_components(component) for option in (getattr(item, "options", None) or []) if isinstance(option, dict) and "label" in option]


def _placeholders_and_titles(component: Any) -> list[str]:
    """Every placeholder and title the components of a tree carry."""
    return [value for item in _iter_components(component) for value in (getattr(item, "placeholder", None), getattr(item, "title", None)) if isinstance(value, str)]


class TestSpanishCopy:
    """The tab speaks Spanish (T-248). A rule is feminine: activa, creada, desactivada."""

    RULES: list[dict[str, Any]] = [
        {"id": "rule_1", "name": "Cursos de Python", "description": "Avisa de un curso de Python", "active": True, "created_at": "2026-11-25T06:10:00"},
        {"id": "rule_2", "name": "Apagada", "active": False},
        {"id": "price_x", "name": "Precio: teclado", "active": True, "auto_managed": True, "source": "price_watch", "severity": "medium", "created_at": "2026-11-25T06:10:00+00:00"},
    ]

    def test_tab_header_and_buttons(self) -> None:
        tab = render_notifications_tab()
        texts = list(_iter_text(tab))

        assert "🔔 Reglas de alerta" in texts
        assert "Crear regla de alerta" in texts
        assert "Actualizar reglas" in texts
        assert "Cancelar" in texts
        assert "Guardar regla" in texts
        _assert_no_english(texts + _placeholders_and_titles(tab))

    def test_rule_cards(self) -> None:
        cards = render_rules_list(self.RULES)

        assert list(_iter_buttons(cards)) == [
            ("delete", "rule_1", "Eliminar"),
            ("toggle", "rule_1", "Desactivar"),
            ("delete", "rule_2", "Eliminar"),
            ("toggle", "rule_2", "Activar"),
            ("pause", "price_x", "Pausar"),
        ]
        texts = list(_iter_text(cards))
        assert texts.count("Activa") == 2
        assert "Desactivada" in texts
        assert "Media" in texts
        assert "Creada: " in texts
        _assert_no_english(texts + _placeholders_and_titles(cards))

    def test_card_defaults(self) -> None:
        """A rule without name, description or date reads in Spanish, not with English placeholders."""
        texts = list(_iter_text(render_rules_list([{"id": "rule_1"}])))

        assert "Regla sin nombre" in texts
        assert "Sin descripción" in texts
        assert texts[texts.index("Creada: ") + 1] == "sin fecha"
        _assert_no_english(texts)

    @pytest.mark.parametrize(
        ("created_at", "shown"),
        [
            ("2026-11-25T06:10:00", "25 nov 2026 06:10 UTC"),  # without its zone, as a file of ours may keep a stamp: that is UTC
            ("2026-11-25T06:10:00+00:00", "25 nov 2026 06:10 UTC"),  # as every producer writes it
            ("2026-11-25T07:10:00+01:00", "25 nov 2026 06:10 UTC"),  # another offset is converted
            ("2026-11-25T06:10:00Z", "25 nov 2026 06:10 UTC"),  # the letter of Zulu, as some sources say it
            ("2026-01-05T00:00:00+00:00", "5 ene 2026 00:00 UTC"),  # day without a leading zero
            ("el otro día", "el otro día"),  # not a date: shown as it comes
        ],
    )
    def test_created_date_in_spanish(self, created_at: str, shown: str) -> None:
        """«Creada» follows the dashboard's date style: day without zero, month abbreviated in lower case, UTC time."""
        texts = list(_iter_text(render_rules_list([{"id": "rule_1", "name": "X", "created_at": created_at}])))

        assert texts[texts.index("Creada: ") + 1] == shown

    def test_empty_list(self) -> None:
        texts = list(_iter_text(render_rules_list([])))

        assert "Todavía no hay reglas de alerta. Pulsa «Crear regla de alerta» para crear la primera." in texts
        _assert_no_english(texts)

    def test_form(self) -> None:
        form = render_rule_form()
        texts = list(_iter_text(form))
        placeholders = [item.placeholder for item in _iter_components(form) if getattr(item, "placeholder", None)]
        options = _option_labels(form)

        assert "Datos de la regla" in texts
        assert "Nombre de la regla *" in texts
        assert "Descripción" in texts
        assert "Configuración básica" in texts
        assert options == ["Activar esta regla"]
        assert placeholders == ["Escribe el nombre de la regla", "Describe qué vigila esta regla"]
        _assert_no_english(texts + placeholders + options)

    def test_modal_header_through_the_callback(self) -> None:
        header = _post(_app(), "rule-modal-header", "children", {"create-rule-btn": ("n_clicks", 1)})

        assert list(_json_texts(header)) == ["Crear regla de alerta"]

    def test_form_through_the_callback(self) -> None:
        body = _post(_app(), "rule-modal-body", "children", {"rule-modal": ("is_open", True)})
        texts = list(_json_texts(body))

        assert "Datos de la regla" in texts
        assert "Escribe el nombre de la regla" in texts
        _assert_no_english(texts)

    def test_the_modal_body_waits_for_the_modal_to_open(self) -> None:
        """T-290: the modal is inserted closed, and a callback firing on mount spent a request per tab opening."""
        app = _app()

        (callback,) = [entry for entry in app._callback_list if entry["output"] == "rule-modal-body.children"]
        assert callback["inputs"] == [{"id": "rule-modal", "property": "is_open"}]
        assert callback["prevent_initial_call"] is True
        assert list(_json_texts(_post(app, "rule-modal-body", "children", {"rule-modal": ("is_open", False)}))) == [""]  # a modal that closes empties its body

    def test_the_modal_closes_from_its_buttons(self) -> None:
        """T-340: neither «Cancelar» nor «Guardar regla» closed the modal; only Escape and the backdrop did."""
        app = _app()

        def ask(changed: str) -> bool:
            inputs = {name: ("n_clicks", None) for name in ("create-rule-btn", "rule-modal-cancel", "rule-modal-save") if name != changed}
            return _post(app, "rule-modal", "is_open", {changed: ("n_clicks", 1), **inputs})

        assert ask("create-rule-btn") is True
        assert ask("rule-modal-cancel") is False
        assert ask("rule-modal-save") is False

    def test_the_list_the_tab_fills(self, isolated_data_root: Path) -> None:
        for rule in self.RULES:
            rules_store.upsert_rule(rule)

        _assert_no_english(list(_json_texts(_open_rules_list_through_the_endpoint())))

    # The save callback declares three State inputs: a request must carry all of them, as the browser sends them.
    SAVE_STATE: dict[str, Any] = {"rule-name-input": ("value", ""), "rule-description-input": ("value", ""), "rule-is-active": ("value", [True])}

    def _save(self, **fields: str) -> Any:
        state = {**self.SAVE_STATE, **{key: ("value", value) for key, value in fields.items()}}
        return _post(_app(), "rule-save-status", "children", {"rule-modal-save": ("n_clicks", 1)}, state)

    def test_saved_message_and_what_reaches_the_store(self, isolated_data_root: Path) -> None:
        status = self._save(**{"rule-name-input": "Cursos de Go", "rule-description-input": "Avisa de un curso de Go"})

        assert list(_json_texts(status)) == ["Regla guardada correctamente."]
        stored = rules_store.load_rules()
        assert [(rule["name"], rule["description"], rule["active"]) for rule in stored] == [("Cursos de Go", "Avisa de un curso de Go", True)]

    def test_saved_message_when_the_name_is_left_empty(self, isolated_data_root: Path) -> None:
        status = self._save()

        assert "Regla guardada correctamente." in list(_json_texts(status))
        assert [rule["name"] for rule in rules_store.load_rules()] == ["Nueva regla de alerta"]

    @pytest.mark.parametrize("kept", ["the clock of UTC", "the zone of Madrid"])
    def test_the_stamps_a_new_rule_is_dated_with_name_utc(self, isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch, kept: str) -> None:
        """T-409: the tab dated a new rule with ``utc_now().isoformat()``, which names no zone.

        The store dates the rule again, with its own clock, when it writes it, so what is checked here is the rule the
        tab hands it. A clock that keeps the zone of Madrid names the same instant as the clock of UTC.
        """
        evening = datetime(2026, 12, 6, 18, 0)
        in_madrid = evening.replace(tzinfo=UTC).astimezone(MADRID)  # the same instant, as a clock that keeps its zone says it
        handed: list[dict[str, Any]] = []

        class Keeper:
            def save_rule(self, rule: dict[str, Any]) -> bool:
                handed.append(rule)
                return True

        monkeypatch.setattr(notifications_tab, "NotificationsManager", Keeper)
        monkeypatch.setattr(notifications_tab, "utc_now", lambda: evening if kept == "the clock of UTC" else in_madrid)

        self._save()

        assert [(rule["created_at"], rule["updated_at"]) for rule in handed] == [("2026-12-06T18:00:00+00:00", "2026-12-06T18:00:00+00:00")]

    def test_message_when_the_store_refuses_the_write(self, isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def refuse(*args: Any, **kwargs: Any) -> None:
            raise rules_store.RulesStoreWriteError("The alert-rule store could not be written (OSError)")  # what the store raises

        monkeypatch.setattr(rules_store, "upsert_rule", refuse)

        status = self._save()

        assert list(_json_texts(status)) == ["Error al guardar la regla"]  # a sentence; the message of the error stays in the log

    def test_message_when_the_store_cannot_be_read(self, isolated_data_root: Path, caplog: pytest.LogCaptureFixture) -> None:
        """T-386: a rule is not saved over a store that cannot be read; the tab says so and the log keeps the type of the error."""
        store = _a_store_that_cannot_be_read(isolated_data_root, "not_json")

        with caplog.at_level(logging.ERROR, logger="src.web.dashboard.components.notifications_tab"):
            status = self._save(**{"rule-name-input": "Cursos de Go"})

        assert list(_json_texts(status)) == ["Error al guardar la regla"]
        assert "RulesStoreCorrupt" in caplog.text
        assert _what_is_in_the_store_folder(store) == {"rules.json": CORRUPT_STORE}

    def test_message_when_saving_raises(self, isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        class Broken:
            def save_rule(self, rule: dict[str, Any]) -> bool:
                raise RuntimeError("boom")

        monkeypatch.setattr(notifications_tab, "NotificationsManager", Broken)

        status = self._save()

        assert list(_json_texts(status)) == ["Error al guardar la regla: RuntimeError: boom"]  # the type and, for a local error, the message (T-410)

    def test_message_when_the_daily_summary_fails(self, isolated_data_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken() -> None:
            raise RuntimeError("sin eventos")

        monkeypatch.setattr(notifications_tab, "build_daily_summary", broken)

        summary = _post(_app(), "daily-summary-container", "children", {"daily-summary-refresh-btn": ("n_clicks", None)})

        assert list(_json_texts(summary)) == ["Error al cargar el resumen diario: RuntimeError: sin eventos"]


def _daily_summary(groups: list[EventGroup] | None = None) -> WatcherEventsSummary:
    """Build a summary fixture (default: courses x2 + data_freshness x1)."""
    if groups is None:
        groups = [
            EventGroup(
                watcher="courses",
                event_type="new_matching_course",
                count=2,
                latest=datetime(2026, 9, 3, 10, 0, 0),
                latest_relative="hace 2 h",
                message="Nuevo curso que matchea tus keywords: Python avanzado",
            ),
            EventGroup(
                watcher="data_freshness",
                event_type="freshness_stale_to_critical",
                count=1,
                latest=datetime(2026, 9, 3, 9, 0, 0),
                latest_relative="hace 3 h",
                message="Itch.io trending: stale → critical (27 h sin datos)",
            ),
        ]
    per_watcher: dict[str, int] = {}
    for group in groups:
        per_watcher[group.watcher] = per_watcher.get(group.watcher, 0) + group.count
    return WatcherEventsSummary(
        total=sum(group.count for group in groups),
        window_hours=24,
        groups=groups,
        per_watcher=per_watcher,
        generated_at=datetime(2026, 9, 3, 12, 0, 0),
    )


def _iter_ids(component: Any) -> Any:
    """Yield every component id in a Dash component tree."""
    comp_id = getattr(component, "id", None)
    if isinstance(comp_id, str):
        yield comp_id
    children = getattr(component, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _iter_ids(child)
    else:
        yield from _iter_ids(children)


class TestDailySummarySection:
    """The 'Últimas 24 h' resumen of watcher events (T-083); in Spanish since T-248: «24 h», «vigilantes»."""

    def test_zero_events_renders_calm_copy(self) -> None:
        """No events render a calm muted note, not an alarm."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary(groups=[]))))
        assert any("Sin eventos en las últimas 24 h. Los vigilantes publicarán aquí sus cambios." in t for t in texts)

    def test_headline_counts_events(self) -> None:
        """The headline states the total for the window."""
        joined = "".join(_iter_text(render_daily_summary_section(_daily_summary())))
        assert "3 eventos en las últimas 24 h" in joined

    def test_singular_headline(self) -> None:
        """One event reads in singular."""
        group = EventGroup(
            watcher="courses",
            event_type="new_matching_course",
            count=1,
            latest=datetime(2026, 9, 3, 10, 0, 0),
            latest_relative="hace 2 h",
            message="Nuevo curso",
        )
        joined = "".join(_iter_text(render_daily_summary_section(_daily_summary(groups=[group]))))
        assert "1 evento en las últimas 24 h" in joined

    def test_group_rows_show_badges_message_and_relative_time(self) -> None:
        """Each group row shows watcher, type, sample message, count and 'hace Xh'."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary())))
        assert "courses" in texts
        assert "new_matching_course" in texts
        assert any("Nuevo curso que matchea tus keywords" in t for t in texts)
        assert "×2" in texts
        assert "hace 2 h" in texts
        assert "hace 3 h" in texts

    def test_per_watcher_footer(self) -> None:
        """The per-watcher breakdown is surfaced as a footer."""
        texts = list(_iter_text(render_daily_summary_section(_daily_summary())))
        assert any(t.startswith("Por vigilante:") for t in texts)
        assert any("courses: 2" in t for t in texts)
        assert any("data_freshness: 1" in t for t in texts)

    def test_tab_layout_keeps_rules_ids_and_adds_summary_ids(self) -> None:
        """The rules section ids stay intact and the summary ids are added."""
        ids = set(_iter_ids(render_notifications_tab()))
        for existing in ("rules-list-container", "rule-save-status", "create-rule-btn", "reload-rules-btn", "rule-modal"):
            assert existing in ids
        for new in ("daily-summary-container", "daily-summary-refresh-btn"):
            assert new in ids
