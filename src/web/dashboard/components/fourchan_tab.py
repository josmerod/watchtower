"""4chan Generals Tab Component for Watchtower Dashboard"""

import math
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import dash_bootstrap_components as dbc
from dash import Input, Output, dcc, html

# dash_table's package __init__ is untyped ("# type: ignore"); the concrete
# module carries the real stubs, so import DataTable from there.
from dash.dash_table.DataTable import DataTable
from dash.dash_table.Format import Format, Group, Scheme

# Import repository pattern (NEW)
from src.etl.fourchan.fourchan_generals_etl import DEFAULT_BOARDS
from src.exceptions.base import error_text
from src.repositories import BaseRepository
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.table import render_items_table
from src.web.dashboard.utils import get_data_path

# Set up logging
logger = get_logger(__name__)

DATA_FILE = Path(get_data_path("4chan_generals", "output", "latest.json"))


# NEW: Repository-based loading (SOLID Pattern)
class FourChanRepository(BaseRepository[list[dict[str, Any]]]):
    """Repository for 4chan generals data."""

    def __init__(self):
        """Initialize 4chan repository."""
        super().__init__(
            data_path=DATA_FILE,
            cache_ttl_seconds=3600,  # 1 hour cache
            enable_cache=True,
        )

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        """Transform JSON data into list of threads.

        Args:
            raw_data: Raw JSON data

        Returns:
            List of thread dictionaries
        """
        if isinstance(raw_data, list):
            return raw_data
        elif isinstance(raw_data, dict):
            return [raw_data]
        else:
            return []


# Create singleton instance
fourchan_repo = FourChanRepository()


# OLD: Direct file loading (commented out for migration - SAFE TO ROLLBACK)
# def load_4chan_data() -> list[dict[str, Any]]:
#     """Load 4chan generals data from JSON file"""
#     try:
#         if not DATA_FILE.exists():
#             logger.warning(f"4chan data file not found: {DATA_FILE}")
#             return []
#
#         with open(DATA_FILE, encoding="utf-8") as f:
#             data = json.load(f)
#
#         logger.info(f"Loaded {len(data)} 4chan general threads")
#         return data
#     except Exception as e:
#         logger.error(f"Error loading 4chan data: {e}")
#         return []


def load_4chan_data() -> list[dict[str, Any]]:
    """Load 4chan generals data using repository pattern (NEW).

    Returns:
        List of 4chan general threads

    This function now uses the repository pattern with built-in caching.
    """
    try:
        data = fourchan_repo.get()
        logger.info(f"Loaded {len(data)} 4chan general threads")
        return data
    except Exception as e:
        logger.error(f"Error loading 4chan data: {error_text(e)}")
        return []


# What each board is about, in the dashboard's language. The list of boards lives in the ETL module; a board
# missing here (one added there later) shows what that module says, in English, after its dash.
BOARD_DESCRIPTIONS_ES = {
    "g": "Tecnología: hardware, software y programación",
    "vg": "Hilos General de videojuegos: un hilo por juego",
    "t": "Torrents y tecnología: compartición de archivos y técnica",
    "pol": "Politically Incorrect: noticias y política",
    "biz": "Negocios y finanzas: mercados, cripto y emprendimiento",
    "sci": "Ciencia y matemáticas: investigación y estudio",
    "tv": "Televisión y cine: series y películas",
    "fit": "Fitness: entrenamiento y salud",
    "mu": "Música: artistas, géneros y producción",
    "v": "Videojuegos: conversación sobre juegos",
    "k": "Armas: armas de fuego y material militar",
    "o": "Automoción: coches y motos",
    "diy": "Bricolaje: mejoras del hogar y proyectos maker",
    "his": "Historia y humanidades: debate histórico",
    "int": "Internacional: hilos General por país o cultura",
}

# The columns of a board's table: the ids are internal, the names are what the reader sees.
COLUMN_NAMES = {
    "activity": "Actividad (respuestas/h)",
    "modified": "Última modificación",
    "preview": "Vista previa del hilo",
    "link": "Enlace al hilo",
}
PREVIEW_CHARS = 120
MISSING = "—"

# The two bands of a board's activity (T-287): its hottest fourth and the fourth after it, each over an absolute floor
# in replies per hour. A scale fixed for every board painted /vg/ all green and /his/ none: the boards move at
# different speeds. The floors keep a slow board from calling 0,6 replies an hour «hot».
HOT_FLOOR = 5.0
WARM_FLOOR = 1.0
# Palette variables, so the bands follow the theme; the cells are painted inline by the table (no sheet forces a
# colour on a DataTable cell since T-287, which is what kept these rules from ever showing).
HOT_BACKGROUND = "color-mix(in srgb, var(--wt-good) 20%, transparent)"
HOT_COLOR = "var(--wt-good)"
WARM_BACKGROUND = "color-mix(in srgb, var(--wt-warn) 18%, transparent)"
WARM_COLOR = "var(--wt-warn)"


def get_board_description(board: str) -> str:
    """What a board is about: in Spanish when the board is known, else the ETL's description after its dash."""
    spanish = BOARD_DESCRIPTIONS_ES.get(board)
    if spanish:
        return spanish
    english = DEFAULT_BOARDS.get(board, f"Board /{board}/")
    return english.split(" - ")[1] if " - " in english else english


def _count(n: int, singular: str, plural: str) -> str:
    """«1 hilo», «4 hilos»."""
    return f"{n} {singular if n == 1 else plural}"


def _relative_date(unix_ts: Any) -> str:
    """Format a unix timestamp as a short relative time («ahora», «45 min», «3 h», «2 d»); «—» without a value."""
    if unix_ts is None or unix_ts == "":
        return MISSING
    try:
        delta = datetime.now() - datetime.fromtimestamp(int(unix_ts))
        seconds = int(delta.total_seconds())
        if seconds < 0:
            return "ahora"
        if seconds < 3600:
            return f"{max(1, seconds // 60)} min"
        if seconds < 86400:
            return f"{seconds // 3600} h"
        return f"{seconds // 86400} d"
    except (ValueError, TypeError, OSError):
        return str(unix_ts)


def _activity_score(thread: dict[str, Any]) -> float:
    """Replies per hour since the thread's last activity (spec 06 FA4)."""
    try:
        replies = float(thread.get("replies") or 0)
        hours = max(1.0, (datetime.now() - datetime.fromtimestamp(int(thread.get("last_modified") or 0))).total_seconds() / 3600)
        return round(replies / hours, 2)
    except (ValueError, TypeError, OSError):
        return 0.0


def _fmt_activity(value: float) -> str:
    """An activity score with a comma decimal («0,30»), the way the table's numeric column shows it."""
    return f"{value:.2f}".replace(".", ",")


def _quantile(ordered: list[float], share: float) -> float:
    """The nearest-rank quantile of scores already sorted (the smallest one at 0, the largest at 1)."""
    if not ordered:
        return 0.0
    rank = max(1, min(len(ordered), math.ceil(share * len(ordered))))
    return ordered[rank - 1]


def _activity_bands(scores: list[float]) -> tuple[float, float]:
    """The floors of a board's hot and warm bands: its hottest fourth and the fourth after it, over the absolute floors."""
    ordered = sorted(scores)
    return max(HOT_FLOOR, _quantile(ordered, 0.75)), max(WARM_FLOOR, _quantile(ordered, 0.5))


def _scale_legend(hot: float, warm: float) -> html.P:
    """One line under a board's table: what the two colours mean on that board."""
    return html.P(
        [
            html.Span("● ", style={"color": HOT_COLOR}),
            f"el cuarto más activo del board (≥ {_fmt_activity(hot)} respuestas/h) · ",
            html.Span("● ", style={"color": WARM_COLOR}),
            f"el cuarto siguiente (≥ {_fmt_activity(warm)}) · sin color, el resto",
        ],
        className="small text-muted mt-2 mb-0",
    )


def _op_text(thread: dict[str, Any]) -> str:
    return "" if thread.get("comment") is None else str(thread["comment"])


def _op_preview(op_text: str) -> str:
    """The first characters of the OP, an ellipsis when there is more (the tooltip holds it all)."""
    if not op_text:
        return MISSING
    return f"{op_text[:PREVIEW_CHARS]}…" if len(op_text) > PREVIEW_CHARS else op_text


def create_board_table(board: str, threads: list[dict[str, Any]]) -> html.Div:
    """Create a table for a specific board's threads"""
    try:
        if not threads:
            return dbc.Alert(f"No se ha detectado ningún hilo General activo en /{board}/ ({get_board_description(board)}).", color="info", className="alert-info")

        # Activity score column (replies/hour, spec FA4): the most active thread first
        scored = sorted((dict(thread, activity=_activity_score(thread)) for thread in threads), key=lambda thread: thread["activity"], reverse=True)
        rows: list[dict[str, Any]] = []
        tooltips: list[dict[str, dict[str, str]]] = []
        for thread in scored:
            op_text = _op_text(thread)
            url = str(thread.get("url") or "")
            rows.append(
                {
                    "activity": thread["activity"],
                    "modified": _relative_date(thread.get("last_modified")),
                    "preview": _op_preview(op_text),
                    "link": f"[Ver hilo]({url})",
                }
            )
            # The tooltip of the preview is the whole OP; the others say what the cell already says.
            tooltips.append({"activity": {"value": _fmt_activity(thread["activity"])}, "modified": {"value": rows[-1]["modified"]}, "preview": {"value": op_text, "type": "markdown"}, "link": {"value": url}})

        # The score stays a number (so the column sorts and the colours below apply) and shows a comma decimal.
        activity_format = Format(precision=2, scheme=Scheme.fixed, group=Group.no, decimal_delimiter=",")
        hot, warm = _activity_bands([thread["activity"] for thread in scored])

        # Create table with the palette's colours (variables, so it follows the theme); the bands are inline styles
        table = DataTable(
            id=f"4chan-table-{board}",
            # The stubs type the rows with a wider key than str: hence the casts, as the table always took them
            data=cast("list[dict[str | float | int, Any]]", rows),
            columns=[
                {"name": COLUMN_NAMES["activity"], "id": "activity", "type": "numeric", "format": activity_format.to_plotly_json()},
                {"name": COLUMN_NAMES["modified"], "id": "modified", "type": "text"},
                {"name": COLUMN_NAMES["preview"], "id": "preview", "type": "text"},
                {"name": COLUMN_NAMES["link"], "id": "link", "type": "text", "presentation": "markdown"},
            ],
            style_cell={
                "textAlign": "left",
                "padding": "12px 16px",
                "fontSize": "14px",
                "fontFamily": "Poppins, sans-serif",
                "backgroundColor": "transparent",  # the rows are painted by the sheets, like every table of the dashboard
                "color": "var(--wt-text)",
                "border": "1px solid var(--wt-border)",
            },
            style_header={
                "backgroundColor": "var(--wt-surface-raised)",
                "color": "var(--wt-text-strong)",
                "fontWeight": "600",
                "borderBottom": "2px solid var(--wt-accent-strong)",
                "textTransform": "uppercase",
                "fontSize": "0.85em",
                "letterSpacing": "0.5px",
            },
            style_data={
                "backgroundColor": "transparent",
                "color": "var(--wt-text)",
                "border": "1px solid var(--wt-border)",
            },
            # Dash's stubs only declare the "if" key; style keys like backgroundColor/color are valid at runtime
            style_data_conditional=[
                {"if": {"row_index": "odd"}, "backgroundColor": "#1b263a"},  # type: ignore[typeddict-unknown-key]  # the stripes of every table
                {  # type: ignore[typeddict-unknown-key]
                    "if": {"state": "selected"},
                    "backgroundColor": "var(--wt-accent)",
                    "color": "var(--wt-accent-contrast)",
                },
                # Activity color coding (spec FA4), on the scale of this board (T-287)
                {"if": {"filter_query": f"{{activity}} >= {hot:.2f}", "column_id": "activity"}, "backgroundColor": HOT_BACKGROUND, "color": HOT_COLOR, "fontWeight": "600"},  # type: ignore[typeddict-unknown-key]
                {"if": {"filter_query": f"{{activity}} >= {warm:.2f} && {{activity}} < {hot:.2f}", "column_id": "activity"}, "backgroundColor": WARM_BACKGROUND, "color": WARM_COLOR},  # type: ignore[typeddict-unknown-key]
            ],
            # The preview wraps, against the table's own stylesheet, which keeps every cell on one line: a one-line preview is a floor
            # of 799 px, and with these headers (143 px wider than the English ones) the table measured 1369 px on a 1366 px page,
            # the link column past the edge. Wrapping, it measures 1228 px in a 1231 px container. The floor keeps a phone's rows
            # at four lines (113 px wide without it, ten lines). Measured in the browser; the whole OP is in the tooltip of the cell.
            style_cell_conditional=[{"if": {"column_id": "preview"}, "whiteSpace": "normal", "minWidth": "240px"}],  # type: ignore[typeddict-unknown-key]
            sort_action="native",
            sort_by=[{"column_id": "activity", "direction": "desc"}],
            filter_action="native",
            filter_options={"placeholder_text": "Filtrar…"},  # the table's own placeholder is English
            page_action="native",
            page_current=0,
            page_size=10,
            tooltip_data=cast("list[dict[str | float | int, Any]]", tooltips),
            css=[
                {
                    "selector": ".dash-table-tooltip",
                    "rule": "background-color: var(--wt-surface); font-family: Poppins, sans-serif; color: var(--wt-text); border: 1px solid var(--wt-border)",
                }
            ],
        )

        return html.Div(
            [
                html.H5(f"/{board}/ – {_count(len(scored), 'hilo', 'hilos')} General", className="mb-2"),
                html.P(
                    get_board_description(board),
                    className="text-muted mb-3",
                    style={"fontSize": "0.9em"},
                ),
                table,
                _scale_legend(hot, warm),
            ]
        )

    except Exception as e:
        logger.error(f"Error creating board table for {board}: {error_text(e)}")
        return dbc.Alert(
            f"Error al crear la tabla del board /{board}/: {error_text(e)}",
            color="danger",
            className="alert-danger",
        )


def render_fourchan_tab() -> html.Div:
    """Render the 4chan generals tab"""
    try:
        data = load_4chan_data()

        if not data:
            return html.Div(
                [
                    dbc.Alert(
                        [
                            html.H4("Sin datos de 4chan todavía.", className="alert-heading"),
                            html.P("No se han encontrado hilos General de 4chan. Ejecuta FourChanGeneralsETL para generar la última instantánea."),
                            html.Hr(),
                            html.P(f"Ubicación esperada de los datos: {DATA_FILE}", className="mb-0"),
                        ],
                        color="warning",
                        className="alert-warning",
                    )
                ],
                className="p-4",
            )

        # Group threads by board
        board_names = {item["board"] for item in data}
        grouped: dict[str, list[dict[str, Any]]] = {b: [] for b in board_names}
        for item in data:
            grouped[item["board"]].append(item)

        # Sort boards by activity (number of threads), then alphabetically
        boards = sorted(board_names, key=lambda b: (-len(grouped[b]), b))

        # Create tabs for each board
        board_content = []

        for _idx, board in enumerate(boards):
            tab_id = f"4chan-board-{board}"

            # Create tab with thread count
            thread_count = len(grouped[board])

            # Create content for this board
            board_content.append(
                dcc.Tab(
                    label=f"/{board}/ ({thread_count})",
                    value=tab_id,
                    children=[html.Div([create_board_table(board, grouped[board])], className="p-3")],
                )
            )

        return html.Div(
            [
                # Header
                dbc.Row(
                    [
                        dbc.Col(
                            [
                                html.H2(
                                    ["📑 4chan – Hilos ", html.Em("General"), " activos"],
                                    className="mb-3",
                                ),
                                html.P(
                                    [
                                        f"Mostrando {_count(len(data), 'hilo General activo', 'hilos General activos')} en {_count(len(boards), 'board', 'boards')}. ",
                                        "Los boards van ordenados por nivel de actividad (los más activos primero).",
                                    ],
                                    className="text-muted",
                                ),
                            ]
                        )
                    ],
                    className="mb-4",
                ),
                # Cross-board global search (spec FA1). dbc.Input is the <input> itself: dcc.Input puts the class on a
                # wrapper and leaves a 211 px box inside it, which cut the placeholder after «boa».
                dbc.Input(
                    id="4chan-global-search",
                    type="text",
                    placeholder="🔎 Buscar en todos los boards… (ej. /dpt/, rust, homelab)",
                    debounce=True,
                    className="form-control mb-2",
                ),
                html.Div(id="4chan-global-results", className="mb-3"),
                # Tabs for different boards
                dcc.Tabs(
                    id="4chan-boards-tabs",
                    value=f"4chan-board-{boards[0]}" if boards else "",
                    children=board_content,
                    style={"marginBottom": "20px"},
                    colors={
                        "border": "#374151",
                        "primary": "#9CA3AF",
                        "background": "#1F2937",
                    },
                ),
            ],
            className="p-4",
        )

    except Exception as e:
        logger.error(f"Error rendering 4chan tab: {error_text(e)}")
        return html.Div(
            [
                dbc.Alert(
                    f"Error al cargar la pestaña de 4chan: {error_text(e)}",
                    color="danger",
                    className="alert-danger",
                )
            ],
            className="p-4",
        )


def register_fourchan_callbacks(app):
    """Register callbacks for 4chan tab."""

    # Cross-board global search (spec FA1)
    @app.callback(
        Output("4chan-global-results", "children"),
        Input("4chan-global-search", "value"),
        prevent_initial_call=True,
    )
    def fourchan_global_search(search_term):
        """Search subject + OP text across every board at once."""
        try:
            term = (search_term or "").strip().lower()
            if not term:
                return html.Div()

            data = load_4chan_data()
            matches = [t for t in data if term in str(t.get("subject") or "").lower() or term in str(t.get("comment") or "").lower()]
            if not matches:
                return dbc.Alert(f"Sin resultados para «{search_term}» en ningún board.", color="info")

            matches.sort(key=_activity_score, reverse=True)
            columns = [
                {"header": "Board", "cell": lambda t: dbc.Badge(f"/{t.get('board', '?')}/", color="secondary")},
                {
                    "header": "Título",
                    "cell": lambda t: html.A(
                        str(t.get("subject") or "(sin título)")[:100],
                        href=t.get("url"),
                        target="_blank",
                        className="text-decoration-none",
                    ),
                },
                {"header": "Actividad (respuestas/h)", "cell": lambda t: _fmt_activity(_activity_score(t))},
                {"header": "Respuestas", "cell": lambda t: t.get("replies", 0)},
                {"header": "Última modificación", "cell": lambda t: _relative_date(t.get("last_modified"))},
            ]
            board_count = len({t.get("board") for t in matches})
            return html.Div(
                [
                    dbc.Alert(f"🔎 {_count(len(matches), 'hilo', 'hilos')} en {_count(board_count, 'board', 'boards')} para «{search_term}»", color="success", className="mb-2"),
                    render_items_table(matches[:50], columns, empty_message="Sin resultados.", wrap_scroll=False),
                ]
            )
        except Exception as e:
            logger.error(f"Error in 4chan global search: {error_text(e)}")
            return dbc.Alert(f"Error en la búsqueda: {error_text(e)}", color="danger")
