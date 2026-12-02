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
        body = {"output": callback["output"], "outputs": {"id": "rules-list-container", "property": "children"}, "inputs": inputs, "changedPropIds": ["reload-rules-btn.n_clicks"], "state": []}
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
