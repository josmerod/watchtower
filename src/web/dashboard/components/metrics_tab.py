"""Metrics Dashboard Tab - ETL Performance and System Health Visualization
Displays ETL metrics, performance charts, and error tracking
"""

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from dash import Input, Output, State, dash_table, dcc, html
from dash.dash_table.Format import Format, Group, Scheme

from src.constants.months import MONTHS_ES
from src.exceptions.base import error_text
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.etl_runs import dead_rows, registered_scripts
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.utils import DARK_FIGURE, GRAPH_CONFIG, get_data_path

# Configure logging
logger = get_logger(__name__)

_FRESHNESS_STYLES = {
    "fresh": ("🟢", "success"),
    "stale": ("🟡", "warning"),
    "critical": ("🔴", "danger"),
}

_MONTHS = MONTHS_ES  # the tab's name for the one table of the months (``constants.months.MONTHS_ES``); Tests/unit/test_metrics_language.py reads it

# The state of a source's last run, as the loader writes it and as the table says it. ``unknown`` is a source with a history of runs and no
# row in the latest aggregate: it was left out of it on purpose (T-372), so the table says that and not that it holds no data (T-385).
STATUS_ES = {"success": "Correcta", "failed": "Fallida", "unknown": "No agregada"}

ERROR_DETAILS_HINT = "Pulsa una fila de la tabla para ver los detalles de sus errores."

# The cell asked for (T-286). A rule on the active state wins over the stripes and the red of a low rate, so the table paints
# that cell with the accent while its details are open. Closed, no rule of the table reaches it — the prop says that no cell is
# active while dash-table remembers one and tints it — and one rule of the sheet does (``zz_visual_refresh.css``).
ACTIVE_OPEN = "color-mix(in srgb, var(--wt-accent) 18%, transparent)"
TABLE_STRIPES = {"if": {"row_index": "odd"}, "backgroundColor": "#1b263a"}  # the stripes of every table of the dashboard
LOW_RATE_RULE = {
    "if": {"filter_query": "{low_rate} > 0", "column_id": "success_rate"},
    "backgroundColor": "color-mix(in srgb, var(--wt-bad) 18%, transparent)",
    "color": "var(--wt-bad)",
    "fontWeight": "600",
}


def _table_rules() -> list[dict[str, Any]]:
    """The conditional styles of the table: the accent on its active cell first, then the stripes and the red of a low rate."""
    return [{"if": {"state": "active"}, "backgroundColor": ACTIVE_OPEN}, TABLE_STRIPES, LOW_RATE_RULE]


def _fmt_int(value) -> str:
    """A count the Spanish way: «1.800»."""
    return f"{int(value):,}".replace(",", ".")


def _fmt_pct(value: float, digits: int = 1) -> str:
    """A rate the Spanish way: «98,5%»."""
    return f"{value:.{digits}f}".replace(".", ",") + "%"


def _format_datetime(value) -> str:
    """A moment as the dashboard writes it: «25 nov 2026 06:10 UTC».

    Takes a datetime or an ISO stamp as a file holds it: a stamp without its zone
    is UTC (T-409), one that carries another offset is converted.
    A text that is no date is shown as it comes; nothing reads «—».
    """
    moment = None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = read_stamp(value)
        except ValueError:
            return value.strip()
    if moment is None:
        return "—"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    moment = moment.astimezone(UTC)
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M} UTC"


def _load_freshness_summary() -> dict | None:
    """Load the data-freshness watcher's latest summary, if it exists."""
    path = Path(DATA_DIR) / "watchers" / "data_freshness" / "freshness_latest.json"
    if not path.exists():
        return None
    try:
        return json.loads(read_text(path))
    except (OSError, ValueError):
        return None


def _render_freshness_card() -> html.Div:
    """Source-freshness card (data_freshness_watcher output) for the Metrics tab."""
    summary = _load_freshness_summary()
    if not summary:
        return html.Div()  # watcher hasn't run yet — render nothing
    counts = summary.get("counts", {})
    offenders = [s for s in summary.get("sources", []) if s["status"] != "fresh"]
    offenders.sort(key=lambda s: (s["status"] != "critical", -(s["age_hours"] or 1e9)))

    def count(kind: str, singular: str, plural: str) -> str:
        n = counts.get(kind, 0)
        return f"{n} {singular if n == 1 else plural}"

    chips = [
        dbc.Badge(f"🟢 {count('fresh', 'fresca', 'frescas')}", color="success", className="me-2"),
        dbc.Badge(f"🟡 {count('stale', 'caducada', 'caducadas')}", color="warning", className="me-2"),
        dbc.Badge(f"🔴 {count('critical', 'crítica', 'críticas')}", color="danger", className="me-2"),
    ]
    rows = [
        html.Li(
            [
                dbc.Badge(f"{age_badge} {s['label']}", color=age_color, className="me-2"),
                html.Small(
                    f"{s['age_hours']:.0f} h" if s["age_hours"] is not None else "sin fichero",
                    className="text-muted",
                ),
            ],
            className="mb-1",
        )
        for s in offenders[:8]
        for age_badge, age_color in [_FRESHNESS_STYLES.get(s["status"], ("❔", "secondary"))]
    ] or [html.Li("Todas las fuentes están frescas ✨", className="text-success")]

    return dbc.Card(
        [
            dbc.CardHeader(html.H5("🩺 Frescura de las fuentes", className="mb-0")),
            dbc.CardBody(
                [
                    html.Div(chips, className="mb-2"),
                    html.Ul(rows, className="mb-0 ms-3"),
                    html.Small(
                        f"Última comprobación: {_format_datetime(str(summary.get('checked_at', '')))} (data_freshness_watcher, tras cada ciclo del orquestador)",
                        className="text-muted",
                    ),
                ]
            ),
        ],
        className="mb-4",
    )


# Constants
# Constants
DATA_DIR = get_data_path("")  # Root data directory


class MetricsManager:
    """Manages metrics data loading and processing for the dashboard.

    Primary source is the orchestrator aggregate ``data/metrics/etl_runs_latest.json``
    (one record per ETL). Run history for trends/errors is rebuilt from per-component
    ``run_summary_*.json`` files, but only those modified within the recent window —
    the data directory can hold tens of thousands of historical summaries and reading
    them all blocks the dashboard for minutes.

    The load is cached (T-180): one directory scan names the runs file and every run
    summary by path, size and mtime, and the files are read again only when that
    stamp changes or the TTL runs out, as the repositories do. Rendering the tab and
    each tick of its interval used to read everything again.
    """

    RECENT_WINDOW_DAYS = 7
    RELOAD_TTL_SECONDS = 300  # upper bound: a reload at least this often, files changed or not
    MAX_HISTORY_FILES = 2000

    def __init__(self):
        """Initialize the MetricsManager."""
        self.metrics_data: list[dict] = []
        self._history: list[dict] = []
        self.loaded = False
        self.last_updated: datetime | None = None
        self._stamp: tuple | None = None  # the files the cached load was built from
        self._lock = threading.Lock()

    def load_data(self, force_refresh: bool = False) -> None:
        """Load per-source metrics, or keep the load already made while its files have not changed.

        Args:
            force_refresh: Read the files again whatever the stamp and the TTL say.
        """
        with self._lock:
            now = datetime.now(UTC)
            stamp = self._scan(Path(DATA_DIR))
            if not force_refresh and self._is_current(stamp, now):
                return

            logger.info("Loading metrics data...")
            try:
                metrics_data, history = self._build(stamp, now)
            except Exception as e:
                # Whatever was loaded before stays on screen, and nothing is cached against
                # files that could not be read: the next call tries again.
                logger.error(f"Error loading metrics data: {error_text(e)}")
                self._stamp = None
                self.loaded = True
                return

            self.metrics_data = metrics_data
            self._history = history
            self._stamp = stamp
            self.last_updated = now
            self.loaded = True
            logger.info(f"Total metrics loaded: {len(metrics_data)} sources")

    def _is_current(self, stamp: tuple, now: datetime) -> bool:
        """Whether the cached load was built from these very files, within the TTL."""
        if self._stamp is None or self.last_updated is None:
            return False
        within_ttl = (now - self.last_updated).total_seconds() < self.RELOAD_TTL_SECONDS
        return within_ttl and stamp == self._stamp

    @staticmethod
    def _scan(root: Path) -> tuple:
        """The runs file and every run summary under ``root``, as (path, mtime_ns, size).

        A directory read, no file opened: this is what every render and every tick
        costs when nothing changed. The order is fixed, so two scans compare equal.
        """
        runs_file = root / "metrics" / "etl_runs_latest.json"
        summaries: list[tuple[str, int, int]] = []
        try:
            components = sorted(entry.path for entry in os.scandir(root) if entry.is_dir())
        except OSError:
            components = []
        for component in components:
            try:
                with os.scandir(os.path.join(component, "output")) as entries:
                    for entry in entries:
                        if entry.name.startswith("run_summary_") and entry.name.endswith(".json"):
                            try:
                                stat = entry.stat()
                            except OSError:
                                continue
                            summaries.append((entry.path, stat.st_mtime_ns, stat.st_size))
            except OSError:
                continue  # no output folder, or unreadable: nothing of this component is in the history
        try:
            stat = runs_file.stat()
            runs_stamp: tuple[str, int, int] | None = (str(runs_file), stat.st_mtime_ns, stat.st_size)
        except OSError:
            runs_stamp = None
        return runs_stamp, tuple(summaries)

    def _build(self, stamp: tuple, now: datetime) -> tuple[list[dict], list[dict]]:
        """Read the files the stamp names and build the per-source records and the run history."""
        runs_stamp, summaries = stamp

        # 1) Latest run per ETL from the orchestrator aggregate, without the rows whose script left the cycle (T-303)
        latest_by_name: dict[str, dict] = {}
        if runs_stamp is not None:
            with open(runs_stamp[0], encoding="utf-8") as f:
                payload = json.load(f)
            records = payload.get("runs", {}) if isinstance(payload, dict) else {}
            records = records if isinstance(records, dict) else {}
            dead = dead_rows(records, registered_scripts(Path(get_project_root())), now)
            latest_by_name = {name: rec for name, rec in records.items() if isinstance(rec, dict) and name not in set(dead)}
            logger.info(f"Latest-run records from orchestrator summary: {len(latest_by_name)}" + (f"; {len(dead)} left out, no registered script" if dead else ""))

        # 2) Recent run history (bounded by mtime window) for trends and error counts
        history = self._load_recent_history(summaries, now)
        logger.info(f"Recent run events loaded: {len(history)}")

        # 3) Aggregate history per source
        stats: dict[str, dict] = {}
        for event in history:
            entry = stats.setdefault(
                event["name"],
                {"runs": 0, "success_runs": 0, "errors": 0, "durations": [], "last": None},
            )
            entry["runs"] += 1
            entry["success_runs"] += 1 if event["success"] else 0
            entry["errors"] += event["error_count"]
            entry["durations"].append(event["duration"])
            if entry["last"] is None or event["timestamp"] > entry["last"]:
                entry["last"] = event["timestamp"]

        # 4) Build one record per source (history sources plus orchestrator summary)
        metrics_data = []
        for name in set(stats) | set(latest_by_name):
            entry = stats.get(name, {"runs": 0, "success_runs": 0, "errors": 0, "durations": [], "last": None})
            latest = latest_by_name.get(name, {})
            last_run_time = self._parse_datetime(latest.get("end_time")) or entry["last"]
            durations = entry["durations"]
            avg_duration = round(sum(durations) / len(durations), 3) if durations else latest.get("duration_seconds", 0.0)
            runs_total = entry["runs"]
            success_rate = round(entry["success_runs"] / runs_total * 100, 1) if runs_total else (100.0 if latest.get("success") else 0.0)
            metrics_data.append(
                {
                    "name": name,
                    "last_run_time": last_run_time,
                    "items_processed": latest.get("records_loaded", 0),
                    "success_count": entry["success_runs"],
                    "error_count": entry["errors"] if runs_total else latest.get("error_count", 0),
                    "avg_duration": avg_duration,
                    "total_duration": round(sum(durations), 3),
                    "error_details": latest.get("errors_detail", latest.get("error_details", [])),
                    "status": "success" if latest.get("success") else ("failed" if latest else "unknown"),
                    "start_time": self._parse_datetime(latest.get("start_time")),
                    "end_time": last_run_time,
                    "success_rate": success_rate,
                    "runs_7d": runs_total,
                }
            )

        # Sort by last run time (newest first)
        metrics_data.sort(
            key=lambda x: x.get("last_run_time") or datetime.min.replace(tzinfo=UTC),
            reverse=True,
        )
        return metrics_data, history

    def _load_recent_history(self, summaries: tuple[tuple[str, int, int], ...], now: datetime) -> list[dict]:
        """Collect run events from the summaries whose mtime falls within the recent window, one per run.

        ``BaseETL`` leaves each run twice, as ``run_summary_<timestamp>.json`` and again, with the same content, as
        ``run_summary_latest.json``. Two summaries are the same run when they carry the same name and the same end
        time (start time when there is none), and a run is told by that, never by the name of its file: one known
        by ``run_summary_latest.json`` alone still counts.
        """
        cutoff = now - timedelta(days=self.RECENT_WINDOW_DAYS)
        events: list[dict] = []
        files_read = 0
        seen: set[tuple] = set()  # (name, time) of the runs counted so far
        for path, mtime_ns, _size in summaries:
            if datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=UTC) < cutoff:
                continue
            if files_read >= self.MAX_HISTORY_FILES:
                logger.warning("History scan hit MAX_HISTORY_FILES cap; trends may be partial")
                break
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                records = data if isinstance(data, list) else [data]
                for rec in records:
                    if not isinstance(rec, dict):
                        continue
                    ts = self._parse_datetime(rec.get("end_time") or rec.get("start_time"))
                    if ts is None:
                        continue
                    name = rec.get("etl_name", rec.get("name", "Unknown ETL"))
                    if (name, ts) in seen:  # the run_summary_latest.json twin of a summary read already
                        continue
                    seen.add((name, ts))
                    events.append(
                        {
                            "name": name,
                            "timestamp": ts,
                            "duration": rec.get("duration_seconds", 0.0),
                            "success": bool(rec.get("success", rec.get("status") == "success")),
                            "error_count": rec.get("error_count", 0),
                        }
                    )
                files_read += 1
            except Exception as e:
                logger.debug(f"Skipping metrics file {path}: {error_text(e)}")
                continue
        return events

    def _parse_datetime(self, date_str):
        """Parse an ISO datetime string into a timezone-aware UTC datetime.

        A stamp without its zone is UTC: ``BaseETL`` wrote its run summaries so
        until T-409, and writes them with their zone since.
        """
        if not date_str or not isinstance(date_str, str):
            return None
        try:
            return in_utc(read_stamp(date_str))
        except ValueError:
            return None

    def get_metrics_summary(self):
        """Get summary statistics across all ETL sources."""
        if not self.loaded:
            self.load_data()

        if not self.metrics_data:
            return {
                "total_sources": 0,
                "avg_success_rate": 0.0,
                "total_items_processed": 0,
                "total_errors": 0,
                "last_24h_errors": 0,
                "last_updated": self.last_updated,
            }

        success_rates = [m["success_rate"] for m in self.metrics_data]
        now = datetime.now(UTC)
        day_ago = now - timedelta(hours=24)
        last_24h_errors = sum(m["error_count"] for m in self.metrics_data if m["last_run_time"] and m["last_run_time"] >= day_ago)

        return {
            "total_sources": len(self.metrics_data),
            "avg_success_rate": round(sum(success_rates) / len(success_rates), 1),
            "total_items_processed": sum(m["items_processed"] for m in self.metrics_data),
            "total_errors": sum(m["error_count"] for m in self.metrics_data),
            "last_24h_errors": last_24h_errors,
            "last_updated": self.last_updated,
        }

    def get_error_counts(self):
        """Get error counts per source for the last 24 hours."""
        if not self.loaded:
            self.load_data()

        error_counts = {}
        now = datetime.now(UTC)
        day_ago = now - timedelta(hours=24)

        for event in self._history:
            if event["error_count"] > 0 and day_ago <= event["timestamp"] <= now:
                error_counts[event["name"]] = error_counts.get(event["name"], 0) + event["error_count"]

        return dict(sorted(error_counts.items(), key=lambda kv: kv[1], reverse=True))

    def get_time_series_data(self, days=7):
        """Get per-run time series data for the specified number of days."""
        if not self.loaded:
            self.load_data()

        now = datetime.now(UTC)
        cutoff_date = now - timedelta(days=days)

        time_series = [
            {
                "timestamp": event["timestamp"],
                "name": event["name"],
                "duration": event["duration"],
                "success_rate": 100.0 if event["success"] else 0.0,
                "status": "success" if event["success"] else "failed",
                "error_count": event["error_count"],
            }
            for event in self._history
            if event["timestamp"] >= cutoff_date
        ]

        time_series.sort(key=lambda x: x["timestamp"])
        return time_series

    def get_source_by_name(self, name):
        """Get metrics data for a specific source by name."""
        if not self.loaded:
            self.load_data()

        for metric in self.metrics_data:
            if metric["name"] == name:
                return metric
        return None


# Global metrics manager instance
metrics_manager = MetricsManager()


def render_metrics_tab():
    """Main render function for the Metrics dashboard tab."""
    # Load metrics data
    metrics_manager.load_data()

    summary = metrics_manager.get_metrics_summary()

    return html.Div(
        [
            # Header with summary statistics
            dbc.Row(
                [
                    dbc.Col(
                        [
                            html.H3(
                                [
                                    icon("chart-line", "me-2"),
                                    "Métricas de los ETL",
                                ],
                                className="text-primary mb-3",
                            ),
                            # Summary cards
                            dbc.Row(
                                [
                                    dbc.Col(
                                        [
                                            dbc.Card(
                                                [
                                                    dbc.CardBody(
                                                        [
                                                            html.H4(
                                                                _fmt_int(summary["total_sources"]),
                                                                className="text-primary mb-0",
                                                            ),
                                                            html.P(
                                                                "Fuentes ETL en total",
                                                                className="text-muted small mb-0",
                                                            ),
                                                        ]
                                                    )
                                                ]
                                            )
                                        ],
                                        xs=12,
                                        sm=6,
                                        md=3,
                                    ),
                                    dbc.Col(
                                        [
                                            dbc.Card(
                                                [
                                                    dbc.CardBody(
                                                        [
                                                            html.H4(
                                                                _fmt_pct(summary["avg_success_rate"]),
                                                                className="text-success mb-0",
                                                            ),
                                                            html.P(
                                                                "Tasa de éxito media",
                                                                className="text-muted small mb-0",
                                                            ),
                                                        ]
                                                    )
                                                ]
                                            )
                                        ],
                                        xs=12,
                                        sm=6,
                                        md=3,
                                    ),
                                    dbc.Col(
                                        [
                                            dbc.Card(
                                                [
                                                    dbc.CardBody(
                                                        [
                                                            html.H4(
                                                                _fmt_int(summary["total_items_processed"]),
                                                                className="text-info mb-0",
                                                            ),
                                                            html.P(
                                                                "Registros procesados",
                                                                className="text-muted small mb-0",
                                                            ),
                                                        ]
                                                    )
                                                ]
                                            )
                                        ],
                                        xs=12,
                                        sm=6,
                                        md=3,
                                    ),
                                    dbc.Col(
                                        [
                                            dbc.Card(
                                                [
                                                    dbc.CardBody(
                                                        [
                                                            html.H4(
                                                                _fmt_int(summary["last_24h_errors"]),
                                                                className="text-danger mb-0",
                                                                style={"color": ("red" if summary["last_24h_errors"] > 0 else "inherit")},
                                                            ),
                                                            html.P(
                                                                "Errores en las últimas 24 h",
                                                                className="text-muted small mb-0",
                                                            ),
                                                        ]
                                                    )
                                                ]
                                            )
                                        ],
                                        xs=12,
                                        sm=6,
                                        md=3,
                                    ),
                                ],
                                className="mb-4",
                            ),
                        ]
                    )
                ]
            ),
            _render_freshness_card(),
            # Charts and tables
            dbc.Row(
                [
                    # Time Series Chart
                    dbc.Col(
                        [
                            dbc.Card(
                                [
                                    dbc.CardHeader(
                                        [
                                            html.H5(
                                                "Rendimiento de los ETL (últimos 7 días)",
                                                className="mb-0",
                                            )
                                        ]
                                    ),
                                    dbc.CardBody(
                                        [
                                            dcc.Graph(
                                                id="metrics-time-series-chart",
                                                figure=create_time_series_chart(metrics_manager.get_time_series_data(days=7)),
                                                config=GRAPH_CONFIG,
                                                style={"height": "400px"},
                                            ),
                                        ]
                                    ),
                                ]
                            ),
                        ],
                        xs=12,
                        md=8,
                    ),
                    # Error Distribution Chart
                    dbc.Col(
                        [
                            dbc.Card(
                                [
                                    # What the chart shows is said here, in the dashboard's type (T-203): a title inside the figure
                                    # came out in Plotly's own font and colour.
                                    dbc.CardHeader(
                                        [
                                            html.H5("Distribución de errores", className="mb-1"),
                                            html.Small("Errores por fuente en las últimas 24 h", className="text-muted"),
                                        ]
                                    ),
                                    dbc.CardBody(
                                        [
                                            dcc.Graph(
                                                id="metrics-error-chart",
                                                figure=create_error_chart(metrics_manager.get_error_counts()),
                                                config=GRAPH_CONFIG,
                                                style={"height": "400px"},
                                            ),
                                        ]
                                    ),
                                ]
                            ),
                        ],
                        xs=12,
                        md=4,
                    ),
                ],
                className="mb-4",
            ),
            # Metrics Table
            dbc.Row(
                [
                    dbc.Col(
                        [
                            dbc.Card(
                                [
                                    dbc.CardHeader([html.H5("Detalle de las fuentes ETL", className="mb-0")]),
                                    dbc.CardBody(
                                        [
                                            # Auto-refresh trigger lives here so the
                                            # callback is registered against the layout
                                            dcc.Interval(id="metrics-update-interval", interval=60 * 1000, n_intervals=0),
                                            html.Div(
                                                create_metrics_table(metrics_manager.metrics_data),
                                                id="metrics-table-container",
                                            ),
                                        ]
                                    ),
                                ]
                            ),
                        ],
                        width=12,
                    ),
                ],
                className="mb-4",
            ),
            # Error details (T-286): hidden until a row of the table is clicked. «Cerrar» lives here for good, so the
            # callback that listens to it always finds its input; the section it closes is the body below.
            html.Div(
                [
                    dbc.Button("Cerrar", id="close-error-details", color="secondary", size="sm", className="float-end mb-2"),
                    html.Div(id="error-details"),
                ],
                id="error-details-card",
                className="clearfix mb-4",
                style={"display": "none"},
            ),
        ]
    )


def register_metrics_callbacks(app):
    """Register callbacks for metrics tab functionality."""

    @app.callback(
        [
            Output("metrics-time-series-chart", "figure"),
            Output("metrics-error-chart", "figure"),
            Output("metrics-table-container", "children"),
        ],
        [Input("metrics-update-interval", "n_intervals")],
        # The render fills these three outputs when the tab opens: a fire on mount built them twice.
        prevent_initial_call=True,
    )
    def update_metrics_data(n_intervals):
        """Update metrics charts and table."""
        try:
            # Serves the cached load unless a file changed since (T-180)
            metrics_manager.load_data()

            # Get time series data for charts
            time_series_data = metrics_manager.get_time_series_data(days=7)

            # Create time series chart
            time_series_fig = create_time_series_chart(time_series_data)

            # Get error counts for error chart
            error_counts = metrics_manager.get_error_counts()
            error_fig = create_error_chart(error_counts)

            # Create metrics table
            metrics_table = create_metrics_table(metrics_manager.metrics_data)

            return time_series_fig, error_fig, metrics_table

        except Exception as e:
            logger.error(f"Error updating metrics data: {error_text(e)}")
            # Return empty components on error
            empty_fig = go.Figure().update_layout(**DARK_FIGURE)
            return (
                empty_fig,
                empty_fig,
                dbc.Alert(f"Error al cargar las métricas: {error_text(e)}", color="danger"),
            )

    @app.callback(
        Output("error-details", "children"),
        Output("error-details-card", "style"),
        Output("metrics-table", "active_cell"),
        Input("metrics-table", "active_cell"),
        Input("close-error-details", "n_clicks"),
        State("metrics-table", "data"),
        # The table is rebuilt every 60 s and the section with it is not: a fire on mount asks for nothing.
        prevent_initial_call=True,
    )
    def show_error_details(active_cell, close_clicks, table_data):
        """Show detailed error logs for the ETL source of the clicked row; «Cerrar» hides them again (T-286)."""
        try:
            return _error_details_for(dash.ctx.triggered_id, active_cell, close_clicks, table_data)
        except Exception as e:
            logger.error(f"Error showing error details: {error_text(e)}")
            return (dash.no_update,) * 3


def _error_details_for(triggered_id: Any, active_cell: dict[str, Any] | None, close_clicks: int | None, table_data: list[dict[str, Any]] | None) -> tuple[Any, Any, Any]:
    """The error section's children, its container's style and the table's active cell for a firing.

    A click on «Cerrar» hides the section and clears the active cell, so the same row can be asked again; the accent
    leaves the cell with the rule of the sheet that matches the closed card. A cell of the table shows the errors of
    its row's source, and says so when it has none. A rebuilt table reports no active cell: that is not a request,
    and whatever is open stays open.
    """
    nothing = (dash.no_update,) * 3
    if triggered_id == "close-error-details":
        if (close_clicks or 0) < 1:
            return nothing
        return html.Div(), {"display": "none"}, None
    if not active_cell or not table_data:
        return nothing
    row = active_cell.get("row")
    if not isinstance(row, int) or not 0 <= row < len(table_data):
        return nothing
    source_name = table_data[row].get("name")
    source_metric = metrics_manager.get_source_by_name(source_name) if source_name else None
    errors = (source_metric or {}).get("error_details") or []
    if source_metric and not errors:
        section = dbc.Alert(f"{source_name} no tiene errores registrados.", color="info", className="mb-0")
    else:
        section = create_error_details_section(source_name, errors)
    return section, {}, dash.no_update


def _empty_figure(message: str) -> go.Figure:
    """A graph with nothing to plot says so, and draws no axes around the sentence."""
    fig = go.Figure().add_annotation(x=0.5, y=0.5, xref="paper", yref="paper", text=message, showarrow=False)
    fig.update_layout(**DARK_FIGURE, xaxis={"visible": False}, yaxis={"visible": False})
    return fig


def create_time_series_chart(time_series_data):
    """Create time series chart for ETL performance trends."""
    if not time_series_data:
        return _empty_figure("Sin datos de ejecuciones en los últimos 7 días.")

    # Create DataFrame for easier plotting
    df = pd.DataFrame(time_series_data)
    df["date"] = df["timestamp"].dt.date

    # Daily aggregates: run count, error count and mean duration across sources
    daily_data = df.groupby("date").agg(runs=("name", "count"), errors=("error_count", "sum"), duration=("duration", "mean")).reset_index()
    # A day without runs keeps its place on the axis, as it had on a date axis: empty bars, a break in the line.
    days = pd.date_range(daily_data["date"].min(), daily_data["date"].max(), freq="D").date
    daily_data = daily_data.set_index("date").reindex(days)
    daily_data[["runs", "errors"]] = daily_data[["runs", "errors"]].fillna(0)
    daily_data = daily_data.reset_index().rename(columns={"index": "date"})
    # The days go in as text («24 nov»), not as dates: Plotly would name the ticks and the hover in English.
    daily_data["day"] = [f"{day.day} {_MONTHS[day.month - 1]}" for day in daily_data["date"]]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=daily_data["day"],
            y=daily_data["runs"],
            name="Ejecuciones",
            marker_color="rgba(31,119,180,0.55)",
            hovertemplate="Ejecuciones: %{y:,.0f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            x=daily_data["day"],
            y=daily_data["errors"],
            name="Errores",
            marker_color="rgba(214,39,40,0.75)",
            hovertemplate="Errores: %{y:,.0f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=daily_data["day"],
            y=daily_data["duration"],
            mode="lines+markers",
            name="Duración media (s)",
            yaxis="y2",
            line={"width": 2},
            marker={"size": 6},
            hovertemplate="Duración media: %{y:,.2f} s<extra></extra>",
        )
    )

    fig.update_layout(
        xaxis_title="Fecha",
        yaxis_title="Ejecuciones / errores",
        yaxis2={"title": "Duración media (s)", "overlaying": "y", "side": "right"},
        hovermode="x unified",
        separators=",.",  # comma decimal, dot for thousands, in the ticks and in the hover
        **DARK_FIGURE,
        height=400,
        barmode="group",
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.0, "xanchor": "right", "x": 1.0},  # over the plot, not over the dates
    )

    return fig


def create_error_chart(error_counts):
    """Create bar chart showing error counts per source."""
    if not error_counts:
        return _empty_figure("Sin errores en las últimas 24 h")

    # Create DataFrame from error counts
    df = pd.DataFrame(list(error_counts.items()), columns=["source", "error_count"])

    # The card header names the chart (T-203): no title inside the figure.
    fig = px.bar(
        df,
        x="source",
        y="error_count",
        labels={"error_count": "Errores", "source": "Fuente ETL"},
        color="error_count",
        color_continuous_scale="Reds",
    )

    fig.update_traces(hovertemplate="%{x}<br>Errores: %{y:,.0f}<extra></extra>")
    fig.update_layout(
        **DARK_FIGURE,
        separators=",.",
        xaxis_title="Fuente ETL",
        yaxis_title="Errores",
        height=400,
        showlegend=False,
    )
    if df["error_count"].nunique() == 1:
        fig.update_layout(coloraxis_showscale=False)  # a scale over one value shows a range of nothing («1.199,6 … 1.200,4»)

    return fig


def create_metrics_table(metrics_data):
    """Create a DataTable displaying ETL metrics."""
    if not metrics_data:
        return dbc.Alert("Sin datos de métricas todavía.", color="info")

    # Counts stay numbers, formatted by the table itself (dot for thousands, comma decimal): the columns keep sorting.
    count_format = Format(precision=0, scheme=Scheme.fixed, group=Group.yes, group_delimiter=".", decimal_delimiter=",")

    # Prepare data for table
    table_data = []
    for metric in metrics_data:
        row = {
            "name": metric["name"],
            "last_run_time": _format_datetime(metric["last_run_time"]),
            "items_processed": metric["items_processed"],
            "runs_7d": metric.get("runs_7d", 0),
            "success_rate": _fmt_pct(metric["success_rate"]),
            "avg_duration": f"{metric['avg_duration']:.2f}".replace(".", ",") + " s",
            "error_count": metric["error_count"],
            "status": STATUS_ES.get(metric["status"], metric["status"]),
            "low_rate": int(metric["success_rate"] < 95),  # a number the colour rule of the rate column can ask (the rate is shown as text)
        }
        table_data.append(row)

    # Create DataTable. The cells are transparent over the rows the sheets paint, like every table of the dashboard,
    # and the palette's variables do the rest; the rule of a low rate is an inline style on its cell.
    table = dash_table.DataTable(
        id="metrics-table",
        data=table_data,
        columns=[
            {"name": "Fuente ETL", "id": "name", "deletable": False},
            {"name": "Última ejecución", "id": "last_run_time", "deletable": False},
            {"name": "Ejecuciones (7 d)", "id": "runs_7d", "deletable": False, "type": "numeric", "format": count_format},
            {"name": "Registros procesados", "id": "items_processed", "deletable": False, "type": "numeric", "format": count_format},
            {"name": "Tasa de éxito", "id": "success_rate", "deletable": False},
            {"name": "Duración media", "id": "avg_duration", "deletable": False},
            {"name": "Errores (7 d)", "id": "error_count", "deletable": False, "type": "numeric", "format": count_format},
            {"name": "Estado", "id": "status", "deletable": False},
            {"name": "", "id": "low_rate", "hidden": True, "type": "numeric"},  # for the colour rule only
        ],
        style_table={"overflowX": "auto"},
        style_cell={"textAlign": "left", "backgroundColor": "transparent", "color": "var(--wt-text)"},
        style_header={"backgroundColor": "var(--wt-surface-raised)", "color": "var(--wt-text-strong)", "fontWeight": "bold"},
        style_data={"backgroundColor": "transparent", "color": "var(--wt-text)"},
        style_data_conditional=_table_rules(),
        page_size=20,
        sort_action="native",
    )

    return html.Div(
        [
            table,
            html.Small(
                f"Última actualización: {_format_datetime(metrics_manager.last_updated or datetime.now(UTC))} | Se actualiza cada 60 s",
                className="text-muted mt-3",
            ),
            html.Small(ERROR_DETAILS_HINT, className="text-muted d-block mt-1"),
        ]
    )


# What stays in the first view of the dump of ``metrics`` that a failed run of the base class leaves as the context of its error
# (``run()`` of ``src/etl/base.py``: every field of ``ETLMetrics``, fourteen keys, 408 characters in one line on screen). The three
# counts of records say where the run stopped: nothing read, in ``extract`` or before it; read and not transformed, in ``transform``;
# transformed and not loaded, in ``load``. The other two say what came before. Neither the stage nor the attempt is in the dump:
# ``_retry_operation`` writes them to the log alone. The stamps, the duration, the checkpoint, the deduplication, the warnings and
# the errors of the run are left to «Todo el contexto» (T-421).
METRICS_KEYS_SHOWN = frozenset({"records_extracted", "records_transformed", "records_loaded", "records_failed", "error_count"})

WHOLE_CONTEXT = "Todo el contexto"  # the closed disclosure under which the whole context stays one click away


def _context_value(value: Any) -> str:
    """One value of a context for the line of its key: a text as it comes and whole, a missing one as «—», the rest as JSON."""
    if value is None:
        return "—"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _context_lines(context: dict[str, Any], depth: int = 0) -> tuple[list[html.Li], bool]:
    """The lines of a dictionary in the first view, one per key, and whether the view leaves something out.

    A value that is a dictionary follows under its key, one level in. The dump of ``metrics`` of a failed run of the base class
    is the one that is cut: ``METRICS_KEYS_SHOWN`` stay in the first view, in the order of the dump, and the rest is read under
    «Todo el contexto». A ``metrics`` that holds none of those keys is no dump of a run, and is painted whole.
    """
    lines: list[html.Li] = []
    left_out = False
    for key, value in context.items():
        label = html.B(str(key))
        if not isinstance(value, dict) or not value:
            lines.append(html.Li([label, f": {_context_value(value)}"], className="mb-1"))
            continue
        if depth == 0 and key == "metrics" and METRICS_KEYS_SHOWN & value.keys():
            left_out = bool(value.keys() - METRICS_KEYS_SHOWN)
            value = {field: item for field, item in value.items() if field in METRICS_KEYS_SHOWN}
        inner, inner_left_out = _context_lines(value, depth + 1)
        lines.append(html.Li([label, ":", html.Ul(inner, className="list-unstyled ms-3")], className="mb-1"))
        left_out = left_out or inner_left_out
    return lines, left_out


def _whole_context(context: dict[str, Any]) -> html.Details:
    """The whole context as the run summary holds it, closed until «Todo el contexto» is clicked.

    The disclosure is the browser's own (``details``): no callback and no id, so nothing fires when it opens. The JSON wraps
    instead of scrolling sideways, and a long one scrolls in place.
    """
    return html.Details(
        [
            html.Summary(WHOLE_CONTEXT, className="small text-muted"),
            html.Pre(json.dumps(context, indent=2, ensure_ascii=False, default=str), className="small text-muted mt-2 mb-0", style={"whiteSpace": "pre-wrap", "overflowWrap": "anywhere", "maxHeight": "20rem"}),
        ],
        className="ms-3",
    )


def _error_context(error: dict[str, Any]) -> list[Any]:
    """The time of an error and its context, as they go under its message.

    They share a line while the context fits one: a text, or none («Sin contexto»). A dictionary is painted one key per line
    under the line of the time (T-421), and when that first view leaves something out the whole context follows, closed under
    «Todo el contexto». Nothing is dropped from the data, only from the first view.
    """
    line = f"Hora: {_format_datetime(error.get('timestamp'))} | Contexto:"
    context = error.get("context")
    if not context:
        return [html.Small(f"{line} Sin contexto")]
    if not isinstance(context, dict):
        return [html.Small(f"{line} {context}")]
    lines, left_out = _context_lines(context)
    block: list[Any] = [html.Small(line), html.Ul(lines, className="list-unstyled small text-muted ms-3 mt-1 mb-0")]
    if left_out:
        block.append(_whole_context(context))
    return block


def create_error_details_section(source_name, error_details):
    """Create the list of a source's last errors; the section around it holds the «Cerrar» button.

    Each error shows its message, then its time and its context (``_error_context``).
    """
    if not error_details:
        return dbc.Alert(f"Sin detalles de errores de {source_name}", color="info")

    error_items = []
    for i, error in enumerate(error_details[:10]):  # Limit to last 10 errors
        error_items.append(
            dbc.Alert(
                [
                    html.H6(f"Error {i + 1}:", className="alert-heading"),
                    html.P(error.get("message", "Error desconocido"), className="mb-2"),
                    *_error_context(error),
                ],
                color="danger",
                className="mb-2",
            )
        )

    if len(error_details) > 10:
        error_items.append(dbc.Alert(f"… y {len(error_details) - 10} errores más", color="warning"))

    return html.Div([html.H5(f"Detalles de errores de {source_name}", className="text-danger mb-3"), html.Div(error_items)])
