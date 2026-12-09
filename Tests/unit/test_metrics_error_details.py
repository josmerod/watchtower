"""The error details of the Metrics tab (T-286): the callback can fire, and what each firing shows.

Until this row the layout had no component with the id the callback wrote to, so the renderer refused it whole and the
details never opened. Fixtures only: the tab reads a temporary data root built here, nothing under ``data/``.

Since T-421 the context of an error is painted one key per line, and the first view keeps what explains a failed run of the
base class (``TestTheContextOfAnError``). Its fixture is the summary of one real run of ``BaseETL``, made under the directory
of the test by an ETL that asks nothing; the root is moved there before the ETL is built.
"""

import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dash
import pytest
from dash import html
from dash.development.base_component import Component

from src.config.settings import get_settings
from src.etl.base import BaseETL, ETLError, ETLMetrics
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


def _lines(node) -> list[str]:
    """One string per line (``Li``) of a rendered tree: what the line says of itself, the lines nested under it apart."""
    lines = []
    for item in _components(node):
        if type(item).__name__ == "Li":
            children = item.children if isinstance(item.children, (list, tuple)) else [item.children]
            lines.append("".join(text for child in children if type(child).__name__ != "Ul" for text in _shown(child)))
    return lines


def _of_kind(node, kind: str) -> list[Component]:
    """Every component of a rendered tree whose class is ``kind``, in document order."""
    return [item for item in _components(node) if type(item).__name__ == kind]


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


# --- The context of an error: one key per line, and a first view that keeps what explains a failed run (T-421) ---

NAME = "open_source_intelligence"  # the source of the row, as it was seen on screen on 2026-12-06
# The keys of the dump of ``metrics`` that stay in the first view: the three counts of records say where the run stopped
# (nothing read, read and not transformed, transformed and not loaded) and the other two say what came before.
SHOWN = ("records_extracted", "records_transformed", "records_loaded", "records_failed", "error_count")


class _DyingETL(BaseETL[dict[str, Any], dict[str, Any]]):
    """Asks nothing: ``extract`` notes one error for a concept, as ``openalex_etl`` did until T-501, and then dies. It never gets past it."""

    def extract(self) -> list[dict[str, Any]]:
        self.metrics.add_error_detail(error_message="Concept failed: machine learning", error_type="HTTPError", context={"concept": "machine learning"})
        raise RuntimeError("no answer")

    def transform(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise AssertionError("the run dies in extract")

    def load(self, data: list[dict[str, Any]]) -> None:
        raise AssertionError("the run dies in extract")


@pytest.fixture
def failed_run(tmp_path, monkeypatch) -> dict:
    """The summary of a run of the base class that died in ``extract``, under the directory of the test.

    The project root is moved there before the ETL is built, because it makes its folders then (what ``Tests/etl/conftest.py``
    does for every ETL test): nothing is asked, and nothing under ``data/`` of the checkout is read or written. The summary
    holds the two kinds of context the tab reads, each on its own error: one key (the concept) and the dump of ``metrics``
    that ``run()`` of ``src/etl/base.py`` leaves on the error that ended the run.
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    with pytest.raises(ETLError):
        _DyingETL(name=NAME, max_retries=0, retry_delay=0, enable_deduplication=False).run()
    summary = tmp_path / "data" / NAME / "output" / "run_summary_latest.json"
    return json.loads(summary.read_text(encoding="utf-8"))


class TestTheContextOfAnError:
    """T-421: the context of an error is painted one key per line, and the first view of a failed run keeps what explains it.

    A text and none read as they did. A dictionary goes under the line of the time, one ``li`` per key. Of the dump of ``metrics``
    only ``SHOWN`` stay in the first view and the whole context sits one click away; every other dictionary is painted whole.
    """
    @staticmethod
    def _alert(error: dict) -> Component:
        """The alert of one error, as the section paints it."""
        (alert,) = _of_kind(tab.create_error_details_section(NAME, [error]), "Alert")
        return alert

    def test_the_premise_is_what_a_failed_run_of_the_base_class_writes(self, failed_run):
        concept, own = failed_run["errors_detail"]

        assert concept["context"] == {"concept": "machine learning"}
        assert list(own["context"]) == ["etl_name", "metrics"]  # two keys, as the board read in its run summary
        assert set(own["context"]["metrics"]) == set(ETLMetrics.model_fields)  # the whole model: fourteen keys today
        assert len(own["context"]["metrics"]) > len(SHOWN)

    def test_the_dump_of_metrics_of_a_failed_run_is_one_key_per_line(self, failed_run):
        (own,) = failed_run["errors_detail"][1:]
        dump = own["context"]
        alert = self._alert(own)

        texts = _shown(alert)
        assert not any("{'" in text for text in texts), texts  # the context came on the line of the time, as a dictionary

        (line,) = [text for text in texts if text.startswith("Hora:")]
        assert re.fullmatch(r"Hora: .+ UTC \| Contexto:", line)  # the time and the label; the context follows under them
        assert _lines(alert) == ["etl_name: " + NAME, "metrics:", *[f"{key}: {dump['metrics'][key]}" for key in SHOWN]]  # and nothing else: the nine others are left out

    def test_the_whole_context_stays_one_click_away(self, failed_run):
        (own,) = failed_run["errors_detail"][1:]
        alert = self._alert(own)

        disclosures = _of_kind(alert, "Details")
        assert len(disclosures) == 1, f"the whole context is not one disclosure away: {len(disclosures)}"  # none without the fix
        (details,) = disclosures
        assert getattr(details, "open", None) is None, "closed: the first view is the short one, and no prop reopens it"  # Dash keeps an unset prop off the component

        (summary,) = _of_kind(details, "Summary")
        assert _shown(summary) == ["Todo el contexto"]
        (whole,) = _of_kind(details, "Pre")
        assert json.loads(whole.children) == own["context"]  # nothing is dropped from the data, only from the first view

    def test_a_context_of_one_key_is_one_line_of_its_own(self, failed_run):
        (concept,) = failed_run["errors_detail"][:1]
        alert = self._alert(concept)

        assert not any("{'" in text for text in _shown(alert))  # it came on the line of the time, as a dictionary
        assert _lines(alert) == ["concept: machine learning"]
        assert _of_kind(alert, "Details") == []  # nothing was left out, so there is nothing to disclose

    @pytest.mark.parametrize("context", ["extract", ["a", "b"]], ids=["a text", "a list"])
    def test_a_context_that_is_no_dictionary_stays_on_the_line_of_the_time(self, context):
        alert = self._alert({"timestamp": None, "context": context})

        assert _shown(alert) == ["Error 1:", "Error desconocido", f"Hora: — | Contexto: {context}"]

    @pytest.mark.parametrize("context", [None, {}, ""], ids=["None", "an empty dictionary", "an empty text"])
    def test_no_context_says_so(self, context):
        alert = self._alert({"timestamp": None, "context": context})

        assert _shown(alert) == ["Error 1:", "Error desconocido", "Hora: — | Contexto: Sin contexto"]

    def test_a_value_is_shown_whole_however_long_and_a_dictionary_that_is_no_dump_is_not_cut(self):
        message = "the site answered with a page that is not the one asked for, " * 8  # a long one: shown whole
        context = {"site": "stackoverflow", "message": message, "tried": ["a", "b"], "attempts": {"first": 1, "second": 2}, "empty": {}, "missing": None}
        alert = self._alert({"timestamp": None, "context": context})

        assert _lines(alert) == ["site: stackoverflow", f"message: {message}", 'tried: ["a", "b"]', "attempts:", "first: 1", "second: 2", "empty: {}", "missing: —"]
        assert _of_kind(alert, "Details") == []  # the first view is the whole of it

    def test_a_key_called_metrics_that_is_no_dump_of_a_run_is_not_cut(self):
        alert = self._alert({"timestamp": None, "context": {"etl_name": "x", "metrics": {"other": 1}}})

        assert _lines(alert) == ["etl_name: x", "metrics:", "other: 1"]
        assert _of_kind(alert, "Details") == []

    def test_the_browser_receives_the_lines_from_the_summary_on_disk(self, failed_run, tmp_path, monkeypatch):
        """One root for the run and for the tab: the section comes out of the files the run wrote, through the callback."""
        monkeypatch.setattr(tab, "DATA_DIR", str(tmp_path / "data"))
        monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())
        rows = _rows(tab.metrics_manager)
        row = next(index for index, item in enumerate(rows) if item["name"] == NAME)

        response = _fire(_app(), rows, cell={"row": row, "column": 0}, clicks=None, changed=["metrics-table.active_cell"])

        texts = _texts(response["error-details"]["children"])
        assert not any("{'" in text for text in texts), texts  # the context came on the line of the time, as a dictionary
        assert "Todo el contexto" in texts
        assert "concept: machine learning" in "".join(texts) and f"etl_name: {NAME}" in "".join(texts)  # each key on a line of its own
        (whole,) = [text for text in texts if text.startswith("{")]
        assert json.loads(whole) == failed_run["errors_detail"][1]["context"]
