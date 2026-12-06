"""The error details of the Metrics tab (T-286): the callback can fire, and what each firing shows.

Until this row the layout had no component with the id the callback wrote to, so the renderer refused it whole and the
details never opened. Fixtures only: the tab reads a temporary data root built here, nothing under ``data/``.
"""

import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import dash
import pytest
from dash import html
from dash.development.base_component import Component

from src.web.dashboard.components import metrics_tab as tab

ERRORS = [{"message": "HTTP 503 al pedir el feed", "timestamp": "2026-12-02T06:00:00", "context": "extract"}, {"timestamp": "2026-12-02T06:05:00"}]
OUTPUT = "..error-details.children...error-details-card.style...metrics-table.active_cell.."  # the key Dash gives a multi-output callback


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = int(datetime.now(UTC).timestamp())
    os.utime(path, (stamp, stamp))


@pytest.fixture
def manager(tmp_path, monkeypatch):
    """A temporary data root with two sources: one clean, one whose last run failed with details."""
    now = datetime.now(UTC).replace(tzinfo=None).isoformat()

    def record(name: str, *, success: bool = True, errors: list = ()) -> dict:
        return {"etl_name": name, "start_time": now, "end_time": now, "duration_seconds": 1.0, "records_loaded": 10, "error_count": len(errors), "errors_detail": list(errors), "success": success}

    _write(tmp_path / "data" / "metrics" / "etl_runs_latest.json", {"generated_at": now, "runs": {"alpha": record("alpha"), "beta": record("beta", success=False, errors=ERRORS)}})
    monkeypatch.setattr(tab, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())
    return tab.metrics_manager


def _app() -> dash.Dash:
    app = dash.Dash("test-metrics-errors", suppress_callback_exceptions=True)
    app.layout = html.Div(id="root")
    tab.register_metrics_callbacks(app)
    return app


def _fire(app: dash.Dash, data: list[dict], *, cell, clicks, changed: list[str]) -> dict:
    """The request the browser makes for a firing of the callback; the response holds what changed."""
    body = {
        "output": OUTPUT,
        "outputs": [{"id": "error-details", "property": "children"}, {"id": "error-details-card", "property": "style"}, {"id": "metrics-table", "property": "active_cell"}],
        "inputs": [{"id": "metrics-table", "property": "active_cell", "value": cell}, {"id": "close-error-details", "property": "n_clicks", "value": clicks}],
        "changedPropIds": changed,
        "state": [{"id": "metrics-table", "property": "data", "value": data}],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-600:]
    return response.get_json()["response"]


def _components(node) -> list[Component]:
    """Every component of a rendered tree, in document order."""
    if isinstance(node, Component):
        return [node] + _components(getattr(node, "children", None))
    if isinstance(node, (list, tuple)):
        return [found for child in node for found in _components(child)]
    return []


def _shown(node) -> list[str]:
    """Every string a rendered component tree shows, in document order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _shown(child)]
    return _shown(getattr(node, "children", None)) if isinstance(node, Component) else []


def _table(manager) -> Component:
    """The DataTable of the tab for this root's metrics."""
    manager.load_data()
    (table,) = [node for node in _components(tab.create_metrics_table(manager.metrics_data)) if getattr(node, "id", None) == "metrics-table"]
    return table


def _texts(node) -> list[str]:
    """Every string a serialized (JSON) component tree shows, in document order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, (list, tuple)):
        return [text for child in node for text in _texts(child)]
    if isinstance(node, dict):
        return _texts(node.get("props", {}).get("children"))
    return []


def _rows(manager) -> list[dict]:
    """The rows of the table as the browser receives them."""
    manager.load_data()
    (table,) = [node for node in _components(tab.create_metrics_table(manager.metrics_data)) if getattr(node, "id", None) == "metrics-table"]
    return table.data


class TestTheCallbackCanFire:
    def test_every_id_it_uses_is_in_the_layout(self, manager):
        layout_ids = {node.id for node in _components(tab.render_metrics_tab()) if isinstance(getattr(node, "id", None), str)}
        callback = _app().callback_map[OUTPUT]
        used = {entry["id"] for entry in callback["inputs"] + callback["state"]}

        assert used <= layout_ids, f"missing from the layout: {sorted(used - layout_ids)}"
        assert {"error-details", "error-details-card", "close-error-details", "metrics-table"} <= layout_ids

    def test_the_section_is_hidden_until_asked_for(self, manager):
        (card,) = [node for node in _components(tab.render_metrics_tab()) if getattr(node, "id", None) == "error-details-card"]

        assert card.style == {"display": "none"}

    def test_it_does_not_fire_on_mount(self):
        (callback,) = [entry for entry in _app()._callback_list if entry["output"] == OUTPUT]

        assert callback["prevent_initial_call"] is True


class TestWhatItShows:
    def test_a_row_shows_the_errors_of_its_source(self, manager):
        rows = _rows(manager)
        beta_row = next(index for index, row in enumerate(rows) if row["name"] == "beta")

        response = _fire(_app(), rows, cell={"row": beta_row, "column": 0}, clicks=None, changed=["metrics-table.active_cell"])

        texts = _texts(response["error-details"]["children"])
        assert "Detalles de errores de beta" in texts
        assert "HTTP 503 al pedir el feed" in texts and "Error desconocido" in texts  # the second error has no message
        assert "Hora: 2 dic 2026 06:00 UTC | Contexto: extract" in texts and "Hora: 2 dic 2026 06:05 UTC | Contexto: Sin contexto" in texts
        assert response["error-details-card"] == {"style": {}}
        assert "metrics-table" not in response  # the cell stays where the user put it

    def test_a_row_without_errors_says_so(self, manager):
        rows = _rows(manager)
        alpha_row = next(index for index, row in enumerate(rows) if row["name"] == "alpha")

        response = _fire(_app(), rows, cell={"row": alpha_row, "column": 7}, clicks=None, changed=["metrics-table.active_cell"])

        assert _texts(response["error-details"]["children"]) == ["alpha no tiene errores registrados."]
        assert response["error-details-card"] == {"style": {}}

    def test_cerrar_hides_the_section_and_clears_the_cell(self, manager):
        response = _fire(_app(), _rows(manager), cell={"row": 0, "column": 0}, clicks=1, changed=["close-error-details.n_clicks"])

        assert response["error-details-card"] == {"style": {"display": "none"}}
        assert response["metrics-table"] == {"active_cell": None}  # the same row can be asked again
        assert _texts(response["error-details"]["children"]) == []

    @pytest.mark.parametrize("clicks", [None, 0])
    def test_cerrar_without_a_click_is_nothing(self, manager, clicks):
        assert _fire(_app(), _rows(manager), cell=None, clicks=clicks, changed=["close-error-details.n_clicks"]) == {}

    def test_a_rebuilt_table_without_a_cell_changes_nothing(self, manager):
        """The table is rebuilt every 60 s: what is open stays open."""

        assert _fire(_app(), _rows(manager), cell=None, clicks=None, changed=["metrics-table.active_cell"]) == {}

    def test_a_row_out_of_the_table_changes_nothing(self, manager):
        assert _fire(_app(), _rows(manager), cell={"row": 99, "column": 0}, clicks=None, changed=["metrics-table.active_cell"]) == {}

    def test_a_failure_is_logged_and_changes_nothing(self, manager, monkeypatch, caplog):
        app = _app()
        rows = _rows(manager)

        def broken(name):
            raise RuntimeError("no hay disco")

        monkeypatch.setattr(manager, "get_source_by_name", broken)
        with caplog.at_level(logging.ERROR, logger=tab.__name__):
            response = _fire(app, rows, cell={"row": 0, "column": 0}, clicks=None, changed=["metrics-table.active_cell"])

        assert response == {}
        assert "Error showing error details: RuntimeError: no hay disco" in caplog.text  # the type before the message (T-410)


class TestTheHint:
    def test_it_sits_under_the_table(self, manager):
        manager.load_data()

        texts = _shown(tab.create_metrics_table(manager.metrics_data))

        assert tab.ERROR_DETAILS_HINT in texts
        assert not any(text.startswith("Pulsa") for text in _shown(tab.create_metrics_table([])))  # no table, no hint

    def test_the_button_is_not_in_the_table(self, manager):
        assert "close-error-details" not in {getattr(node, "id", None) for node in _components(tab.create_metrics_table(manager.metrics_data))}


class TestTheActiveCellFollowsTheDetails:
    """dash-table keeps the asked cell as its active one after «Cerrar» (measured in a browser: its memory outlives the prop), tints it with a
    colour no rule of the table reaches once the prop is cleared, and lets a rule on the active state beat the stripes and the red of a
    low rate (measured too). So the table paints the accent, and one rule of the sheet — the only one allowed ``!important`` on a cell —
    gives the closed cell its row's colour through a variable."""

    SHEET = Path(__file__).resolve().parents[2] / "src" / "web" / "dashboard" / "assets" / "zz_visual_refresh.css"
    EVEN = "#metrics-table-container {\n    --wt-cell-closed: transparent;\n}"
    ODD = "#metrics-table-container tbody tr:nth-child(odd) {\n    --wt-cell-closed: #1b263a;\n}"
    CLOSED = 'div:has(> #error-details-card[style*="display: none"]) #metrics-table-container .dash-cell.cell--selected {\n    background-color: var(--wt-cell-closed) !important;\n}'

    def _rules(self) -> str:
        return re.sub(r"/\*.*?\*/", "", self.SHEET.read_text(encoding="utf-8"), flags=re.S).replace("\r\n", "\n")

    def test_the_sheet_closes_on_the_row_s_colour_and_only_when_closed(self):
        rules = self._rules()

        assert self.EVEN in rules and self.ODD in rules and self.CLOSED in rules

    def test_the_table_paints_the_accent_on_its_active_cell(self, manager):
        assert _table(manager).style_data_conditional == tab._table_rules()
        (active, *rest) = tab._table_rules()
        assert active == {"if": {"state": "active"}, "backgroundColor": tab.ACTIVE_OPEN} and rest == [tab.TABLE_STRIPES, tab.LOW_RATE_RULE]
