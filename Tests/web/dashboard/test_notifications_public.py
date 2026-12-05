"""The rules of «Precios» are private too (T-251): the Notifications tab does not list them through the public hostname.

The tab's rules callback is asked the way a browser asks it — POST /_dash-update-component — once under the public
host and once under a name of the user's network. Fixtures only: the store is a file under ``tmp_path``, filled
with the producers' own builders (``rules_store``); the names here are made up and no real address appears.
"""

import json
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pytest

from src.alerts import rules_store
from src.web.dashboard import app as dashboard_app
from src.web.dashboard.components import notifications_tab as tab

PUBLIC_HOST = "watchtower.josmerod.es"
NETWORK_HOST = "tower:7780"
PRODUCT_NAME = "Producto de prueba"
HAND_MADE = {"id": "rule-hand-made", "name": "Mi regla", "description": "Una regla escrita a mano", "active": True, "created_at": "2026-12-01T12:00:00+00:00"}


def _store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A store with one rule of each kind — a price rule, a freshness rule, a hand-made one — under ``tmp_path``."""
    path = tmp_path / "data" / "alerts" / "rules.json"
    monkeypatch.setattr(rules_store, "default_rules_file", lambda: path)
    price = rules_store.build_price_rule([{"product_id": "p-1", "name": PRODUCT_NAME, "platform": "shopmania", "platform_label": "ShopMania", "price": 10.0, "target_price": 15.0, "under_target": True, "currency": "EUR", "date": "2026-12-01"}])
    assert price is not None and price["source"] == "price_watch" and PRODUCT_NAME in price["name"]
    freshness = rules_store.build_freshness_rule({"key": "infoq", "label": "InfoQ", "status": "stale", "age_hours": 30.0, "severity": "high"})
    assert freshness["source"] == "data_freshness"
    for rule in (price, freshness, HAND_MADE):
        rules_store.upsert_rule(rule, rules_file=path)
    return path


def _cards(body: str) -> list[dict[str, Any]]:
    """The cards of the rules list in an answer of the callback, each with the texts it shows."""
    cards: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child)
        elif isinstance(node, dict):
            if node.get("type") == "Card":
                cards.append({"text": json.dumps(node, ensure_ascii=False)})
            walk(node.get("props", {}).get("children"))

    walk(json.loads(body)["response"]["rules-list-container"]["children"])
    return cards


class TestTheRule:
    @pytest.mark.parametrize(("host", "shown"), [(PUBLIC_HOST, False), (f"{PUBLIC_HOST.upper()}:7780", False), ("tower:7780", True), ("localhost:7780", True)])
    def test_only_the_public_host_leaves_the_price_rules_out(self, host: str, shown: bool) -> None:
        price = {"id": "price_p-1", "source": "price_watch"}
        others = [{"id": "freshness_infoq", "source": "data_freshness"}, HAND_MADE]

        with dashboard_app.app.server.test_request_context("/", headers={"Host": host}):
            assert tab.visible_rules([price, *others]) == ([price, *others] if shown else others)

    def test_outside_a_request_nothing_is_hidden(self) -> None:
        assert tab.visible_rules([{"id": "price_p-1", "source": "price_watch"}]) == [{"id": "price_p-1", "source": "price_watch"}]


class TestTheCallback:
    def _app(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
        _store(tmp_path, monkeypatch)
        app = dash.Dash("test-notifications-public", external_stylesheets=[dbc.themes.BOOTSTRAP])
        app.layout = tab.render_notifications_tab()
        tab.register_notifications_callbacks(app)
        return app

    def _ask(self, app: dash.Dash, host: str) -> str:
        callback = next(cb for cb in app._callback_list if "rules-list-container.children" in cb["output"])
        inputs = [{"id": ident, "property": "n_clicks", "value": 0 if ident != "reload-rules-btn" else 1} for ident in ("reload-rules-btn", "create-rule-btn", "rule-modal-save", "rule-modal-cancel")]
        inputs += [[], []]  # the dialogs' confirmations and the cards' buttons (pattern ids): none clicked
        outputs = [{"id": ident, "property": "children"} for ident in ("rules-list-container", "rule-save-status")]
        body = {"output": callback["output"], "outputs": outputs, "inputs": inputs, "changedPropIds": ["reload-rules-btn.n_clicks"], "state": []}
        response = app.server.test_client().post("/_dash-update-component", json=body, headers={"Host": host})

        assert response.status_code == 200, response.get_data(as_text=True)
        return response.get_data(as_text=True)

    def test_the_public_host_lists_the_other_rules_and_not_the_prices(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cards = _cards(self._ask(self._app(tmp_path, monkeypatch), PUBLIC_HOST))

        assert len(cards) == 2, cards
        assert not any(PRODUCT_NAME in card["text"] or "Gestionada por Precios" in card["text"] for card in cards)
        assert any("Mi regla" in card["text"] for card in cards)
        assert any("Frescura" in card["text"] for card in cards)

    def test_the_network_gets_the_whole_list(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        cards = _cards(self._ask(self._app(tmp_path, monkeypatch), NETWORK_HOST))

        assert len(cards) == 3, cards
        assert sum(PRODUCT_NAME in card["text"] for card in cards) == 1

    def test_the_store_is_the_same_under_both_names(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = _store(tmp_path, monkeypatch)
        app = self._app(tmp_path, monkeypatch)
        before = path.read_text(encoding="utf-8")

        self._ask(app, PUBLIC_HOST)
        self._ask(app, NETWORK_HOST)

        assert path.read_text(encoding="utf-8") == before
        assert len(rules_store.load_rules(path)) == 3


class TestTheLayout:
    """The tab draws the list when it is rendered (T-330): the page follows the same rule as the answer."""

    @pytest.mark.parametrize(("host", "shown"), [(PUBLIC_HOST, False), (NETWORK_HOST, True)])
    def test_the_page_drawn_under_a_host_lists_the_same_rules_as_the_callback(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, shown: bool) -> None:
        _store(tmp_path, monkeypatch)

        with dashboard_app.app.server.test_request_context("/", headers={"Host": host}):
            rendered = str(tab.render_notifications_tab())

        assert (PRODUCT_NAME in rendered) is shown
        assert "Mi regla" in rendered and "Frescura" in rendered


def _sid(ident: dict[str, Any]) -> str:
    """A pattern id as the renderer stringifies it: JSON, keys sorted, no spaces."""
    return json.dumps(ident, sort_keys=True, separators=(",", ":"))


def _button(action: str | None, rule_id: str) -> dict[str, Any]:
    """The pattern id of a card's button; ``action=None`` is the confirmation dialog of «Eliminar»."""
    return {"type": tab.RULE_CONFIRM_TYPE, "rule": rule_id} if action is None else {"type": tab.RULE_ACTION_TYPE, "action": action, "rule": rule_id}


def _act(app: dash.Dash, host: str, action: str | None, rule_id: str, prop: str = "n_clicks") -> int:
    """Click a card's button the way the browser does; return the status of the answer."""
    (callback,) = [cb for cb in app._callback_list if "rules-list-container.children" in cb["output"]]
    ident = _button(action, rule_id)
    inputs: list[Any] = [{"id": ident_, "property": "n_clicks", "value": None} for ident_ in ("reload-rules-btn", "create-rule-btn", "rule-modal-save", "rule-modal-cancel")]
    inputs.append([{"id": _sid(ident), "property": prop, "value": 1}] if prop == "submit_n_clicks" else [])
    inputs.append([] if prop == "submit_n_clicks" else [{"id": _sid(ident), "property": prop, "value": 1}])
    body = {
        "output": callback["output"],
        "outputs": [{"id": ident_, "property": "children"} for ident_ in ("rules-list-container", "rule-save-status")],
        "inputs": inputs,
        "state": [],
        "changedPropIds": [f"{_sid(ident)}.{prop}"],
    }
    return app.server.test_client().post("/_dash-update-component", json=body, headers={"Host": host}).status_code


def _nodes(tree: Any) -> Any:
    """Every component object of a tree, the root first."""
    yield tree
    children = getattr(tree, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            if not isinstance(child, str):
                yield from _nodes(child)


def _pattern_buttons(tree: Any) -> list[tuple[str, str]]:
    """The ``(action, rule id)`` of every rule button in a component tree."""
    return [(node.id["action"], node.id["rule"]) for node in _nodes(tree) if isinstance(getattr(node, "id", None), dict) and node.id.get("type") == tab.RULE_ACTION_TYPE]


class TestThePublicPageChangesNothing:
    """T-285: under the public hostname the tab is read-only, the way «Precios» is (T-251)."""

    def _app(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
        _store(tmp_path, monkeypatch)
        app = dash.Dash("test-notifications-public-actions", external_stylesheets=[dbc.themes.BOOTSTRAP])
        app.layout = tab.render_notifications_tab()
        tab.register_notifications_callbacks(app)
        return app

    @pytest.mark.parametrize(("action", "rule_id", "prop"), [(None, "rule-hand-made", "submit_n_clicks"), ("toggle", "rule-hand-made", "n_clicks"), ("pause", "data_freshness_infoq", "n_clicks"), ("pause", "price_p-1", "n_clicks")])
    def test_an_action_on_a_rule_gets_no_answer(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str | None, rule_id: str, prop: str) -> None:
        path = _store(tmp_path, monkeypatch)
        app = self._app(tmp_path, monkeypatch)
        before = path.read_text(encoding="utf-8")

        assert _act(app, PUBLIC_HOST, action, rule_id, prop) == 204

        assert path.read_text(encoding="utf-8") == before

    def test_the_same_action_still_works_on_the_network(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = _store(tmp_path, monkeypatch)
        app = self._app(tmp_path, monkeypatch)

        assert _act(app, NETWORK_HOST, "toggle", "rule-hand-made") == 200
        assert next(rule for rule in rules_store.load_rules(path) if rule["id"] == "rule-hand-made")["active"] is False

    def test_the_public_host_creates_no_rule(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        path = _store(tmp_path, monkeypatch)
        app = self._app(tmp_path, monkeypatch)
        before = path.read_text(encoding="utf-8")
        state = [{"id": ident, "property": "value", "value": value} for ident, value in (("rule-name-input", "Una regla"), ("rule-description-input", ""), ("rule-is-active", [True]))]
        body = {"output": "rule-save-status.children", "outputs": {"id": "rule-save-status", "property": "children"}, "inputs": [{"id": "rule-modal-save", "property": "n_clicks", "value": 1}], "state": state, "changedPropIds": ["rule-modal-save.n_clicks"]}

        response = app.server.test_client().post("/_dash-update-component", json=body, headers={"Host": PUBLIC_HOST})

        assert response.status_code == 204
        assert path.read_text(encoding="utf-8") == before

    def test_the_public_page_draws_no_button_and_says_it_is_read_only(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _store(tmp_path, monkeypatch)
        with dashboard_app.app.server.test_request_context("/", headers={"Host": PUBLIC_HOST}):
            public = tab.render_notifications_tab()
        with dashboard_app.app.server.test_request_context("/", headers={"Host": NETWORK_HOST}):
            network = tab.render_notifications_tab()

        (create,) = [node for node in _nodes(public) if getattr(node, "id", None) == "create-rule-btn"]
        assert getattr(create, "style", None) == {"display": "none"}  # hidden, not dropped: its Input keeps the list's callback alive
        assert _pattern_buttons(public) == []
        assert "solo lectura" in str(public) and "Crea y gestiona" not in str(public)
        assert sorted(_pattern_buttons(network)) == [("delete", "rule-hand-made"), ("pause", "data_freshness_infoq"), ("pause", "price_p-1"), ("toggle", "rule-hand-made")]
        (create,) = [node for node in _nodes(network) if getattr(node, "id", None) == "create-rule-btn"]
        assert getattr(create, "style", None) is None


CORRUPT_STORE = "{not json"  # a store cut before its first rule: neither JSON nor a list of rules
STORE_UNREADABLE = "El almacén de reglas de alerta no se puede leer ahora mismo: no se puede abrir o no contiene una lista de reglas. No se ha cambiado nada. El tipo del error está en el registro del panel."


class TestAStoreThatCannotBeRead:
    """T-386: a store that cannot be read is an error state of the tab under both names: one sentence, never the text of the error."""

    def _corrupt(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        path = tmp_path / "data" / "alerts" / "rules.json"
        path.parent.mkdir(parents=True)
        path.write_text(CORRUPT_STORE, encoding="utf-8")
        monkeypatch.setattr(rules_store, "default_rules_file", lambda: path)
        return path

    def _untouched(self, path: Path) -> bool:
        return sorted(entry.name for entry in path.parent.iterdir()) == ["rules.json"] and path.read_text(encoding="utf-8") == CORRUPT_STORE

    @pytest.mark.parametrize("host", [PUBLIC_HOST, NETWORK_HOST])
    def test_the_page_shows_the_error_state_and_never_the_text_of_the_error(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str) -> None:
        path = self._corrupt(tmp_path, monkeypatch)

        with dashboard_app.app.server.test_request_context("/", headers={"Host": host}):
            rendered = str(tab.render_notifications_tab())

        assert STORE_UNREADABLE in rendered
        assert "JSONDecodeError" not in rendered and "alert-rule store" not in rendered  # the page carries no text of the error, under the public name either
        assert "Todavía no hay reglas" not in rendered  # a store that cannot be read does not read as «no rules»
        assert self._untouched(path)

    @pytest.mark.parametrize("host", [PUBLIC_HOST, NETWORK_HOST])
    def test_the_list_asked_again_shows_the_error_state(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str) -> None:
        path = self._corrupt(tmp_path, monkeypatch)
        app = dash.Dash("test-notifications-public-corrupt", external_stylesheets=[dbc.themes.BOOTSTRAP])
        app.layout = tab.render_notifications_tab()
        tab.register_notifications_callbacks(app)
        callback = next(cb for cb in app._callback_list if "rules-list-container.children" in cb["output"])
        inputs = [{"id": ident, "property": "n_clicks", "value": 1 if ident == "reload-rules-btn" else 0} for ident in ("reload-rules-btn", "create-rule-btn", "rule-modal-save", "rule-modal-cancel")]
        body = {"output": callback["output"], "outputs": [{"id": ident, "property": "children"} for ident in ("rules-list-container", "rule-save-status")], "inputs": [*inputs, [], []], "changedPropIds": ["reload-rules-btn.n_clicks"], "state": []}

        response = app.server.test_client().post("/_dash-update-component", json=body, headers={"Host": host})

        assert response.status_code == 200, response.get_data(as_text=True)
        answer = json.dumps(json.loads(response.get_data(as_text=True)), ensure_ascii=False)  # as the browser reads it whatever the escaping on the wire
        assert STORE_UNREADABLE in answer and "JSONDecodeError" not in answer and "alert-rule store" not in answer
        assert self._untouched(path)
