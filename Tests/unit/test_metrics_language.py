"""The Metrics tab speaks Spanish (T-248): cards, freshness, charts, table, messages.

The tab was English from its title down. Every string it writes itself is checked here against the glossary of wave 7,
numbers included: comma decimal, dot for thousands, a space before a unit, dates as «1 dic 2026».

Fixtures only. The tab is rendered over a temporary data root built here: nothing under ``data/`` is read or written.
The loader measures the seven-day window and the last 24 hours from the real clock, so every stamp is relative to it.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.web.dashboard.components import metrics_tab as tab

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)  # replaced by the fixture with the real clock, on the hour


def _iso(hours_ago: float) -> str:
    """The naive ISO stamp BaseETL writes (``utcnow().isoformat()``): the loader reads it as UTC."""
    return (NOW - timedelta(hours=hours_ago)).replace(tzinfo=None).isoformat()


def _fmt(hours_ago: float) -> str:
    """The tab's own rendering of NOW minus some hours: what a cell or a footer is expected to say."""
    return tab._format_datetime(NOW - timedelta(hours=hours_ago))


def _record(name: str, hours_ago: float, *, success: bool = True, errors: int = 0, loaded: int = 0, duration: float = 1.0) -> dict:
    return {"etl_name": name, "start_time": _iso(hours_ago), "end_time": _iso(hours_ago), "duration_seconds": duration, "records_loaded": loaded, "error_count": errors, "errors_detail": [], "success": success}


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    stamp = int(datetime.now(timezone.utc).timestamp())
    os.utime(path, (stamp, stamp))


@pytest.fixture
def data_root(tmp_path, monkeypatch) -> Path:
    """Two sources the orchestrator knows and one it does not, an error with its detail, and a freshness summary."""
    global NOW
    NOW = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    data = tmp_path / "data"
    monkeypatch.setattr(tab, "DATA_DIR", str(data))
    monkeypatch.setattr(tab, "metrics_manager", tab.MetricsManager())
    news = {"etl_name": "news_get_hn", "start_time": _iso(1), "end_time": _iso(1), "duration_seconds": 4.3, "records_loaded": 1788, "error_count": 0, "errors_detail": [], "success": True}
    courses = {
        "etl_name": "courses_etl",
        "start_time": _iso(2),
        "end_time": _iso(2),
        "duration_seconds": 12.3,
        "records_loaded": 12,
        "error_count": 2,
        "errors_detail": [{"message": "HTTP 503 al pedir el índice", "timestamp": _iso(2), "context": "fetch"}],
        "success": False,
    }
    _write(data / "metrics" / "etl_runs_latest.json", {"generated_at": _iso(0), "runs": {"news_get_hn": news, "courses_etl": courses}})
    summaries = (
        ("news_get_hn", news),
        ("news_get_hn", {**news, "end_time": _iso(5), "start_time": _iso(5)}),
        ("courses_etl", courses),
        ("legacy_etl", _record("legacy_etl", 3, loaded=7, duration=0.5)),
    )
    for index, (name, record) in enumerate(summaries):
        _write(data / name / "output" / f"run_summary_{index}.json", record)
    _write(
        data / "watchers" / "data_freshness" / "freshness_latest.json",
        {
            "checked_at": "2026-11-30T10:15:21.034170+00:00",
            "counts": {"fresh": 3, "stale": 1, "critical": 1},
            "sources": [
                {"key": "a", "label": "Fuente A", "status": "fresh", "age_hours": 1.0, "exists": True},
                {"key": "b", "label": "Fuente B", "status": "stale", "age_hours": 30.0, "exists": True},
                {"key": "c", "label": "Fuente C", "status": "critical", "age_hours": None, "exists": False},
            ],
        },
    )
    return data


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def _texts(node) -> list[str]:
    """Every string a component tree shows (a bare number too), and every tooltip, placeholder and column name it carries."""
    out = []
    for item in _walk(node):
        if isinstance(item, (str, int, float)):
            out.append(str(item))
            continue
        for attribute in ("placeholder", "title"):
            value = getattr(item, attribute, None)
            if isinstance(value, str):
                out.append(value)
        columns = getattr(item, "columns", None)
        if isinstance(columns, list):
            out.extend(str(column.get("name")) for column in columns if isinstance(column, dict))
    return out


def _figure_texts(figure) -> list[str]:
    """Every word a Plotly figure draws: trace names, axis titles, annotations, tick labels."""
    layout = figure.layout
    out = [str(trace.name) for trace in figure.data if trace.name is not None]
    for key in ("xaxis", "yaxis", "yaxis2", "xaxis2"):
        axis = getattr(layout, key, None)
        if axis is not None and axis.title.text is not None:
            out.append(str(axis.title.text))
    out += [str(annotation.text) for annotation in (layout.annotations or []) if annotation.text is not None]
    out += [str(label) for label in (layout.xaxis.ticktext or [])]
    return out


def _components(node, class_name: str) -> list:
    return [item for item in _walk(node) if type(item).__name__ == class_name]


# What the tab said before T-248. None of it may come back.
ENGLISH_LEFT = (
    "ETL Metrics Dashboard",
    "Total ETL Sources",
    "Avg Success Rate",
    "Items Processed",
    "Last 24h Errors",
    "Source Freshness",
    "stale",
    "check",
    "run del",
    "Performance Trends",
    "Error Distribution",
    "Error count by source",
    "Runs",
    "Errors",
    "Avg duration",
    "Date",
    "No time series",
    "No errors in last",
    "Error Count",
    "ETL Source",
    "No metrics data",
    "Last updated",
    "Auto-refresh",
    "Error loading metrics",
    "No error details",
    "Error Details for",
    "Close",
    "Unknown error",
    "Time:",
    "Context:",
    "No context",
    "more errors",
    "N/A",
)


def _assert_no_english(texts: list[str]) -> None:
    joined = "\n".join(texts)
    for word in ENGLISH_LEFT:
        assert re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![a-z])", joined) is None, f"English left: {word!r} in {texts}"


def _freshness_card(layout):
    return next(card for card in _components(layout, "Card") if any("Frescura de las fuentes" in text for text in _texts(card)))


class TestSummaryCards:
    def test_titles(self, data_root):
        texts = _texts(tab.render_metrics_tab())

        assert "Métricas de los ETL" in texts
        assert "Fuentes ETL en total" in texts
        assert "Tasa de éxito media" in texts
        assert "Registros procesados" in texts
        assert "Errores en las últimas 24 h" in texts

    def test_numbers(self, data_root):
        """Three sources, 1.800 records (dot for thousands), the mean rate with a comma, the errors of the last day."""
        texts = _texts(tab.render_metrics_tab())

        start = texts.index("Fuentes ETL en total") - 1
        assert texts[start : start + 8] == ["3", "Fuentes ETL en total", "66,7%", "Tasa de éxito media", "1.800", "Registros procesados", "2", "Errores en las últimas 24 h"]

    def test_nothing_english_on_the_tab(self, data_root):
        _assert_no_english(_texts(tab.render_metrics_tab()))


class TestFreshnessCard:
    def test_counts_in_spanish_and_singular(self, data_root):
        texts = _texts(_freshness_card(tab.render_metrics_tab()))

        assert "🩺 Frescura de las fuentes" in texts
        assert "🟢 3 frescas" in texts
        assert "🟡 1 caducada" in texts  # one source: singular
        assert "🔴 1 crítica" in texts
        assert "30 h" in texts  # a space before the unit
        assert "sin fichero" in texts

    def test_footer_names_the_watcher_with_a_spanish_date(self, data_root):
        texts = _texts(_freshness_card(tab.render_metrics_tab()))

        assert "Última comprobación: 30 nov 2026 10:15 UTC (data_freshness_watcher, tras cada ciclo del orquestador)" in texts

    def test_all_fresh(self, data_root, tmp_path):
        summary_path = tmp_path / "data" / "watchers" / "data_freshness" / "freshness_latest.json"
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        for source in summary["sources"]:
            source["status"] = "fresh"
        summary["counts"] = {"fresh": 3, "stale": 0, "critical": 0}
        summary_path.write_text(json.dumps(summary), encoding="utf-8")

        texts = _texts(_freshness_card(tab.render_metrics_tab()))

        assert "🟡 0 caducadas" in texts and "🔴 0 críticas" in texts  # none: plural
        assert "Todas las fuentes están frescas ✨" in texts

    def test_nothing_english_on_the_card(self, data_root):
        _assert_no_english(_texts(_freshness_card(tab.render_metrics_tab())))


class TestCharts:
    def test_every_word_of_both_figures(self, data_root):
        layout = tab.render_metrics_tab()
        trends, errors = (graph.figure for graph in _components(layout, "Graph"))

        assert "Ejecuciones" in _figure_texts(trends) and "Errores" in _figure_texts(trends) and "Duración media (s)" in _figure_texts(trends)
        assert "Fecha" in _figure_texts(trends) and "Ejecuciones / errores" in _figure_texts(trends)
        assert "Fuente ETL" in _figure_texts(errors)
        _assert_no_english(_figure_texts(trends) + _figure_texts(errors))

    def test_the_dates_of_the_axis_are_spanish(self):
        """Plotly draws date ticks in English on its own («Nov 24»): the days go in as Spanish text instead."""
        import pandas as pd

        stamps = pd.date_range("2026-11-20", periods=3, freq="D", tz="UTC")
        runs = [{"timestamp": stamp, "name": "news", "error_count": 0, "duration": 1.0} for stamp in stamps]
        figure = tab.create_time_series_chart(runs)

        assert [list(trace.x) for trace in figure.data] == [["20 nov", "21 nov", "22 nov"]] * 3

    def test_a_day_without_runs_keeps_its_place_on_the_axis(self):
        """On a text axis a gap between two days with runs would close by itself: the days in between stay, empty."""
        import math

        import pandas as pd

        first, last = pd.Timestamp("2026-11-20", tz="UTC"), pd.Timestamp("2026-11-24", tz="UTC")
        runs = [
            {"timestamp": first, "name": "news", "error_count": 1, "duration": 4.0},
            {"timestamp": first, "name": "jobs", "error_count": 0, "duration": 2.0},
            {"timestamp": last, "name": "news", "error_count": 3, "duration": 6.0},
        ]
        runs_trace, errors_trace, duration_trace = tab.create_time_series_chart(runs).data
        durations = list(duration_trace.y)

        assert list(runs_trace.x) == ["20 nov", "21 nov", "22 nov", "23 nov", "24 nov"]
        assert list(runs_trace.y) == [2, 0, 0, 0, 1] and list(errors_trace.y) == [1, 0, 0, 0, 3]
        assert durations[0] == 3.0 and durations[-1] == 6.0 and all(math.isnan(value) for value in durations[1:-1])

    def test_the_hover_says_its_numbers_in_spanish(self):
        """Plotly's own hover cuts a trace name at 15 characters («Duración med...») and prints raw floats: each trace says its line."""
        import pandas as pd

        runs = [{"timestamp": pd.Timestamp("2026-11-20", tz="UTC"), "name": "news", "error_count": 1200, "duration": 16.80299}]
        figure = tab.create_time_series_chart(runs)

        assert [trace.hovertemplate for trace in figure.data] == ["Ejecuciones: %{y:,.0f}<extra></extra>", "Errores: %{y:,.0f}<extra></extra>", "Duración media: %{y:,.2f} s<extra></extra>"]
        assert figure.layout.separators == ",."  # comma decimal, dot for thousands: in the ticks as in the hover

    def test_the_error_chart_hover_names_the_source_and_the_count(self):
        figure = tab.create_error_chart({"news_get_hn": 1200, "courses_etl": 2})

        assert figure.data[0].hovertemplate == "%{x}<br>Errores: %{y:,.0f}<extra></extra>"
        assert figure.layout.separators == ",."

    def test_one_bar_carries_no_colour_scale(self):
        """A scale over a single value spans a range of nothing («1.199,6 … 1.200,4»): one bar, no scale."""

        assert tab.create_error_chart({"news_get_hn": 1200}).layout.coloraxis.showscale is False
        assert tab.create_error_chart({"news_get_hn": 1200, "courses_etl": 2}).layout.coloraxis.showscale is not False

    def test_empty_figures_say_so(self):
        trends, errors = tab.create_time_series_chart([]), tab.create_error_chart({})

        assert trends.layout.annotations[0].text == "Sin datos de ejecuciones en los últimos 7 días."
        assert errors.layout.annotations[0].text == "Sin errores en las últimas 24 h"


class TestTable:
    def test_headers(self, data_root):
        (table,) = _components(tab.render_metrics_tab(), "DataTable")

        assert [column["name"] for column in table.columns if not column.get("hidden")] == ["Fuente ETL", "Última ejecución", "Ejecuciones (7 d)", "Registros procesados", "Tasa de éxito", "Duración media", "Errores (7 d)", "Estado"]

    def test_cells(self, data_root):
        """Rates and durations with a comma, the unit apart, the state in Spanish, the date as the dashboard writes it."""
        (table,) = _components(tab.render_metrics_tab(), "DataTable")
        rows = {row["name"]: row for row in table.data}

        assert rows["news_get_hn"]["success_rate"] == "100,0%"
        assert rows["news_get_hn"]["avg_duration"] == "4,30 s"
        assert rows["courses_etl"]["avg_duration"] == "12,30 s"
        assert rows["courses_etl"]["success_rate"] == "0,0%"
        assert rows["news_get_hn"]["status"] == "Correcta" and rows["courses_etl"]["status"] == "Fallida" and rows["legacy_etl"]["status"] == "No agregada"  # a history of runs and no row in the aggregate (T-385)
        assert rows["news_get_hn"]["last_run_time"] == _fmt(1)
        assert rows["news_get_hn"]["runs_7d"] == 2 and rows["legacy_etl"]["runs_7d"] == 1

    def test_counts_stay_numbers_and_show_thousands_with_a_dot(self, data_root):
        """«Registros procesados» keeps numeric cells (so the column sorts) and names its separators."""
        (table,) = _components(tab.render_metrics_tab(), "DataTable")
        column = next(column for column in table.columns if column["id"] == "items_processed")

        assert column["type"] == "numeric"
        assert column["format"].to_plotly_json()["locale"] == {"group": ".", "decimal": ","}
        assert {row["name"]: row["items_processed"] for row in table.data}["news_get_hn"] == 1788

    def test_footer(self, data_root):
        tab.metrics_manager.load_data()
        table_div = tab.create_metrics_table(tab.metrics_manager.metrics_data)

        assert any(text.startswith("Última actualización: ") and text.endswith("UTC | Se actualiza cada 60 s") for text in _texts(table_div))

    def test_no_footer_without_a_table(self):
        assert not any(text.startswith("Última actualización: ") for text in _texts(tab.create_metrics_table([])))

    def test_empty_table(self):
        (alert,) = _components(tab.create_metrics_table([]), "Alert")

        assert _texts(alert) == ["Sin datos de métricas todavía."]

    def test_nothing_english_in_the_table(self, data_root):
        _assert_no_english(_texts(tab.create_metrics_table(tab.metrics_manager.metrics_data)))


class TestMessages:
    def test_error_details(self):
        section = tab.create_error_details_section("courses_etl", [{"message": "HTTP 503", "timestamp": "2026-12-01T10:00:00", "context": "fetch"}, {"timestamp": None}])

        texts = _texts(section)
        assert "Detalles de errores de courses_etl" in texts
        assert "Error 1:" in texts and "Error 2:" in texts
        assert "Error desconocido" in texts  # the second entry has no message
        assert "Hora: 1 dic 2026 10:00 UTC | Contexto: fetch" in texts
        assert "Hora: — | Contexto: Sin contexto" in texts

    def test_error_details_overflow(self):
        section = tab.create_error_details_section("x", [{"message": f"m{i}"} for i in range(12)])

        assert "… y 2 errores más" in _texts(section)

    def test_no_error_details(self):
        (alert,) = _components(tab.create_error_details_section("x", []), "Alert")

        assert _texts(alert) == ["Sin detalles de errores de x"]

    def test_the_message_of_a_failed_refresh(self, data_root, monkeypatch):
        import dash
        from dash import html

        def broken(*args, **kwargs):
            raise RuntimeError("no hay disco")

        monkeypatch.setattr(tab.MetricsManager, "_scan", staticmethod(broken))
        app = dash.Dash("test-metrics", suppress_callback_exceptions=True)
        app.layout = html.Div(id="root")
        tab.register_metrics_callbacks(app)
        callback = next(entry for entry in app._callback_list if "metrics-table-container" in entry["output"])
        outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in callback["output"][2:-2].split("...")]
        body = {
            "output": callback["output"],
            "outputs": outputs,
            "inputs": [{"id": "metrics-update-interval", "property": "n_intervals", "value": 1}],
            "changedPropIds": ["metrics-update-interval.n_intervals"],
            "state": [],
        }

        response = app.server.test_client().post("/_dash-update-component", json=body)

        assert response.status_code == 200
        assert response.get_json()["response"]["metrics-table-container"]["children"]["props"]["children"] == "Error al cargar las métricas: RuntimeError: no hay disco"  # the type before the message (T-410)

    def test_dates_and_the_empty_date(self, data_root):
        assert tab._format_datetime(NOW) == f"{NOW.day} {tab._MONTHS[NOW.month - 1]} {NOW.year} {NOW:%H:%M} UTC"
        assert tab._format_datetime("2026-12-01T10:05:00") == "1 dic 2026 10:05 UTC"  # a stamp from an ETL, read as UTC
        assert tab._format_datetime("2026-12-01T10:05:00+02:00") == "1 dic 2026 08:05 UTC"  # another offset, converted
        assert tab._format_datetime("ayer") == "ayer"  # not a date: shown as it comes
        assert tab._format_datetime(None) == "—"
