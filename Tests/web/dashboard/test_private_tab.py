"""The private tab (T-251): «Precios» is neither drawn nor answered through the public hostname.

The dashboard is asked the way a browser asks it — GET /_dash-layout, GET /, POST /_dash-update-component — once
under the public host and once under a name of the user's network (a server name, ``localhost``). Fixtures only:
no network, no real ``data/`` (the tab's files live under ``tmp_path``). The names here are the public hostname the
code holds and made-up private ones; no real address of any network appears in this file.
"""

import json
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pytest
from dash.exceptions import PreventUpdate

from src.web.dashboard import app as dashboard_app
from src.web.dashboard.components import price_watch_tab as tab
from src.web.dashboard.visibility import PRIVATE_TABS, hidden_tabs, is_public_request

PUBLIC_HOST = "watchtower.josmerod.es"
NETWORK_HOST = "tower:7780"
PRODUCT_NAME = "Producto de prueba"
TAB_IDS = [tab_.tab_id for tab_ in dashboard_app._NAV_TABS]


def _write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _point_at(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The tab reads ``data/`` under ``root``; a list and one priced product are there."""
    _write(root / "data" / "price_watch" / "products.json", {"products": []})
    _write(
        root / "data" / "price_watch" / "price_watch_latest.json",
        {
            "generated_at": "2026-12-01T12:00:00+00:00",
            "products": 1,
            "rows": [{"product_id": "p-1", "name": PRODUCT_NAME, "platform": "shopmania", "platform_label": "ShopMania", "price": 10.0, "target_price": 15.0, "under_target": True, "currency": "EUR", "date": "2026-12-01", "url": "https://example.invalid/offer"}],
        },
    )
    monkeypatch.setattr(tab, "get_data_path", lambda *parts: str(root / "data" / Path(*parts)))


def _tab_ids(layout: Any) -> list[str]:
    """The ids of every ``Tab`` of a layout, as the browser receives it (JSON) or as Python holds it.

    A single child is a dict in the JSON and the component itself in Python; several are a list either way.
    """
    if isinstance(layout, (list, tuple)):
        return [ident for child in layout for ident in _tab_ids(child)]
    if layout is None or isinstance(layout, (str, bytes)):
        return []
    if isinstance(layout, dict):
        props = layout.get("props", {})
        found = [props["tab_id"]] if layout.get("type") == "Tab" and "tab_id" in props else []
        return found + _tab_ids(props.get("children"))
    ident = getattr(layout, "tab_id", None)
    found = [ident] if ident and type(layout).__name__ == "Tab" else []
    return found + _tab_ids(getattr(layout, "children", None))


def _post(app: dash.Dash, headers: dict[str, str]) -> tuple[int, str]:
    """Ask the tab's callback for the first page the way the browser does."""
    callback = next(cb for cb in app._callback_list if "price-watch-results.children" in cb["output"])
    body = {
        "output": callback["output"],
        "outputs": [{"id": ident, "property": prop} for ident, prop in (("price-watch-results", "children"), ("price-watch-pager", "children"), ("price-watch-page", "data"), ("price-watch-pager", "hidden"))],
        "inputs": [
            {"id": "price-watch-search", "property": "value", "value": None},
            {"id": "price-watch-prev", "property": "n_clicks", "value": None},
            {"id": "price-watch-next", "property": "n_clicks", "value": 1},
        ],
        "state": [{"id": "price-watch-page", "property": "data", "value": 1}],
        "changedPropIds": ["price-watch-next.n_clicks"],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body, headers=headers)
    return response.status_code, response.get_data(as_text=True)


class TestTheRule:
    def test_outside_a_request_nothing_is_hidden(self) -> None:
        assert not is_public_request()
        assert hidden_tabs() == frozenset()

    def test_the_only_private_tab_is_precios(self) -> None:
        assert frozenset({"tab-price-watch"}) == PRIVATE_TABS
        assert set(TAB_IDS) >= PRIVATE_TABS

    @pytest.mark.parametrize(
        ("host", "forwarded", "public"),
        [
            (PUBLIC_HOST, None, True),
            (f"{PUBLIC_HOST}:7780", None, True),  # the port is not part of the name
            (PUBLIC_HOST.upper(), None, True),  # neither is the case
            (PUBLIC_HOST, "watchtower.josmerod.es", True),
            (NETWORK_HOST, PUBLIC_HOST, True),  # a proxy that rewrote Host kept the original here
            (PUBLIC_HOST, NETWORK_HOST, True),  # a header the client adds cannot make a public request private
            (NETWORK_HOST, None, False),
            ("localhost:7780", None, False),
            ("[::1]:7780", None, False),
            (f"{PUBLIC_HOST}.example.invalid", None, False),  # another name altogether
        ],
    )
    def test_what_names_the_public_host(self, host: str, forwarded: str | None, public: bool) -> None:
        headers = {"Host": host}
        if forwarded:
            headers["X-Forwarded-Host"] = forwarded
        with dashboard_app.app.server.test_request_context("/", headers=headers):
            assert is_public_request() is public, headers
            assert hidden_tabs() == (PRIVATE_TABS if public else frozenset())


class TestThePage:
    def test_the_public_page_leaves_the_private_tab_out(self) -> None:
        response = dashboard_app.app.server.test_client().get("/_dash-layout", headers={"Host": PUBLIC_HOST})

        assert response.status_code == 200
        assert _tab_ids(response.get_json()) == [ident for ident in TAB_IDS if ident not in PRIVATE_TABS]

    @pytest.mark.parametrize("host", [None, NETWORK_HOST, "localhost:7780"])
    def test_every_other_name_gets_the_whole_bar(self, host: str | None) -> None:
        headers = {"Host": host} if host else {}

        assert _tab_ids(dashboard_app.app.server.test_client().get("/_dash-layout", headers=headers).get_json()) == TAB_IDS

    def test_a_private_tab_asked_through_the_public_host_is_not_drawn(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _point_at(monkeypatch, tmp_path)
        with dashboard_app.app.server.test_request_context("/", headers={"Host": PUBLIC_HOST}), pytest.raises(PreventUpdate):
            dashboard_app.render_active_tab("tab-price-watch")

        with dashboard_app.app.server.test_request_context("/", headers={"Host": NETWORK_HOST}):
            assert PRODUCT_NAME not in str(dashboard_app.render_active_tab("tab-news"))
            assert PRODUCT_NAME in str(dashboard_app.render_active_tab("tab-price-watch"))


class TestTheCallbacks:
    def _app(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
        _point_at(monkeypatch, tmp_path)
        app = dash.Dash("test-private-tab", external_stylesheets=[dbc.themes.BOOTSTRAP])
        app.layout = tab.render_price_watch_tab()
        tab.register_price_watch_callbacks(app)
        return app

    def test_the_public_host_gets_no_answer(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        status, body = _post(self._app(tmp_path, monkeypatch), {"Host": PUBLIC_HOST})

        assert status == 204, body
        assert PRODUCT_NAME not in body

    def test_the_network_gets_the_page(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        status, body = _post(self._app(tmp_path, monkeypatch), {"Host": NETWORK_HOST})

        assert status == 200, body
        assert PRODUCT_NAME in body


class TestTheHeaderSpeaksSpanish:
    """T-248: the page header, the system summary and the hostname of the API (T-121)."""

    def test_the_head_and_the_header(self) -> None:
        client = dashboard_app.app.server.test_client()
        page = client.get("/").get_data(as_text=True)
        header = json.dumps(client.get("/_dash-layout").get_json(), ensure_ascii=False)  # the skeleton is empty: React draws the header from this

        assert f'<meta name="wt-api-base" content="{dashboard_app.PUBLIC_API_BASE}">' in page
        assert 'content="Watchtower: datos frescos' in page
        for spanish in ("Inteligencia en tiempo real", "Abrir la API", "Documentación", "Salud (JSON)", "Estado del sistema"):
            assert spanish in header, spanish
        for english in ("Live intelligence console", "Open API", "Health JSON", "Refresh Tabs", "Fresh feeds, deals"):
            assert english not in header and english not in page, english

    def test_the_docs_redirect_follows_the_constant(self) -> None:
        response = dashboard_app.app.server.test_client().get("/api-docs")

        assert response.status_code == 302
        assert response.headers["Location"] == f"{dashboard_app.PUBLIC_API_BASE}/docs"

    def test_the_system_summary_cards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class Health:
            status = "ok"
            details = {"failed_sources": ["a", "b", "c", "d"], "degraded_sources": ["e"], "failure_percentage": 3.5, "total_etl_runs": 119, "failed_runs": 4}
            uptime_seconds = 3 * 3600 + 20 * 60

        monkeypatch.setattr(dashboard_app.health_monitor, "calculate_overall_health", lambda: Health())
        cards = str(dashboard_app.update_ops_summary(1, True))

        for spanish in ("Estado del sistema", "sano", "3,5 % de las fuentes con fallo", "Fuentes ETL", "4 con fallo / 1 degradadas", "Fuentes con fallos", "+1 más", "Tiempo activo del dashboard", "3 h 20 min", "Se actualiza solo cada 5 minutos"):
            assert spanish in cards, spanish

    def test_the_system_summary_is_read_when_the_strip_opens_and_not_before(self) -> None:
        """T-330: the strip is collapsed by default; its cards are drawn when it opens, and closing it asks for nothing."""
        (cards,) = [entry for entry in dashboard_app.app._callback_list if entry["output"] == "ops-summary-cards.children"]
        assert cards["prevent_initial_call"] is True
        assert [(entry["id"], entry["property"]) for entry in cards["inputs"]] == [("ops-summary-refresh", "n_intervals"), ("ops-summary-collapse", "is_open")]
        _layout = dashboard_app.app.server.test_client().get("/_dash-layout").get_json()

        def nodes(tree: Any) -> Any:
            if isinstance(tree, list):
                for child in tree:
                    yield from nodes(child)
            elif isinstance(tree, dict):
                yield tree
                yield from nodes(tree.get("props", {}).get("children"))

        (interval,) = [node for node in nodes(_layout) if node.get("props", {}).get("id") == "ops-summary-refresh"]
        assert interval["props"]["disabled"] is True

        with pytest.raises(PreventUpdate):
            dashboard_app.update_ops_summary(0, False)

    @pytest.mark.parametrize(
        ("seconds", "text"),
        [(None, "desconocido"), (0, "0 min"), (59, "0 min"), (60, "1 min"), (3 * 3600 + 20 * 60, "3 h 20 min"), (50 * 3600, "2 d 2 h")],
    )
    def test_uptime_in_spanish(self, seconds: int | None, text: str) -> None:
        assert dashboard_app._format_uptime(seconds) == text
