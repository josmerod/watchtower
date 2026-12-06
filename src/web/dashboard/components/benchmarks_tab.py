"""AI Benchmarks Tab — community leaderboard + LiveBench + BridgeBench + model leaderboard.

Displays model performance across several benchmark sources:
- Community LLM Leaderboard: the LMArena text boards (overall, coding, math) from the live dataset
- LiveBench: contamination-free LLM benchmark with per-category scores
  (reasoning, coding, agentic coding, mathematics, ...)
- BridgeBench.ai: AI coding benchmarks (the V3 leaderboard: its overall score and nine axes, plus the Security and Reasoning rankings)
- New Models: OpenRouter catalog diff — models added to the public listing
  since the previous run (keyless, with per-Mtok pricing and context)
- Model Leaderboard: one row per text model OpenRouter routes, with the Intelligence Index OpenRouter
  republishes, the Arena rating of LMArena, prices, context and release date, plus LMArena's
  text-to-image arena. Keyless: ``src/etl/benchmarks/model_leaderboard_etl.py`` writes the three files
"""

import json
import math
import os
import re
from typing import Any, TypedDict

import dash_bootstrap_components as dbc
from dash import Input, Output, dcc, html

from src.exceptions.base import error_text
from src.utils.datetime_utils import read_stamp
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.search_utils import create_search_input, filter_content
from src.web.dashboard.utils import DROPDOWN_LABELS, get_data_path

logger = get_logger(__name__)

# ── Data files ──────────────────────────────────────────────


def _benchmark_file(name: str) -> str:
    """The path of a file under data/benchmarks/, as every other tab resolves it: the project root of this run."""
    return get_data_path("benchmarks", name)


# ═══════════════════════════════════════════════════════════════
# SECTION 1: BridgeBench.ai (unchanged from original)
# ═══════════════════════════════════════════════════════════════


def _load_benchmark_category(category: str) -> list[dict]:
    """Load benchmark JSON for a given category."""
    data_path = _benchmark_file(f"bridgebench_{category}.json")
    if not os.path.exists(data_path):
        logger.warning(f"Benchmark data not found: {data_path}")
        return []
    return json.loads(read_text(data_path)).get("models", [])


class _BenchmarkCategory(TypedDict):
    """Shape of one BENCHMARK_CATEGORIES entry (keys stay str at runtime)."""

    label: str
    description: str
    columns: list[str]
    numeric_cols: set[str]


BENCHMARK_CATEGORIES: dict[str, _BenchmarkCategory] = {
    "overall": {
        "label": "🏆 General",
        "description": "Clasificación de BridgeBench V3: la nota global de cada modelo y sus nueve ejes. El color compara cada nota con la mejor y la peor de su columna.",
        "columns": ["rank", "model", "overall", "reasoning", "frontend", "backend", "one_shot", "security", "trustworthiness", "efficiency", "speed", "cost"],
        "numeric_cols": {"overall", "reasoning", "frontend", "backend", "one_shot", "security", "trustworthiness", "efficiency", "speed", "cost"},
    },
    "security": {
        "label": "🔒 Seguridad",
        "description": "Eje de seguridad del código con IA: detección de vulnerabilidades y programación segura.",
        "columns": ["rank", "model", "score"],
        "numeric_cols": {"score"},
    },
    "reasoning": {
        "label": "🧠 Razonamiento",
        "description": "Eje de razonamiento de la IA: razonamiento lógico y resolución de problemas en código.",
        "columns": ["rank", "model", "score"],
        "numeric_cols": {"score"},
    },
}

# The tab's words, in Spanish. "Front End" and "Back End" are the names BridgeBench gives two of its axes.
COLUMN_LABELS = {
    "rank": "#",
    "model": "Modelo",
    "overall": "General",
    "reasoning": "Razon.",
    "frontend": "Front End",
    "backend": "Back End",
    "one_shot": "1 intento",
    "security": "Seg.",
    "trustworthiness": "Confianza",
    "efficiency": "Efic.",
    "speed": "Veloc.",
    "cost": "Coste",
    "score": "Puntuación",
}


def _score_cell(value: str, is_numeric: bool, scale: tuple[float, float] | None = None) -> html.Td:
    """Build a score cell: centred, and given the class that colours it against the column's best and worst when `scale` is given; else printed as it is."""
    if not is_numeric or value in ("—", ""):
        return html.Td(value, style={"textAlign": "center"})

    try:
        score = float(value)
    except (ValueError, TypeError):
        return html.Td(value, style={"textAlign": "center"})

    if scale is None:
        return html.Td(value, style={"textAlign": "center"})
    low, high = scale
    norm = (score - low) / (high - low) * 100 if high > low else 50.0

    bucket = "top" if norm >= 80 else "high" if norm >= 60 else "mid" if norm >= 40 else "low"

    # The colour is a class, not an inline style: both sheets paint every cell one text colour with !important, and an inline colour loses.
    return html.Td(value, className=f"wt-score wt-score-{bucket}", style={"textAlign": "center", "fontWeight": "600", "fontSize": "0.9rem"})


def _rank_cell(rank: int) -> html.Td:
    """Style rank cell — medals for top 3."""
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    if rank in medals:
        return html.Td(f"{medals[rank]} {rank}", style={"textAlign": "center", "fontWeight": "700", "fontSize": "1rem"})
    return html.Td(str(rank), style={"textAlign": "center", "color": "#6c757d"})


def _build_table(models: list[dict], category: str) -> html.Div | html.Table:
    """Build a styled table for benchmark data."""
    if not models:
        return html.Div("Sin datos.", className="text-muted p-3")

    config = BENCHMARK_CATEGORIES[category]
    columns = config["columns"]
    numeric_cols = config["numeric_cols"]
    scales = {col: (min(values), max(values)) for col in columns if col in numeric_cols and (values := [float(m[col]) for m in models if isinstance(m.get(col), (int, float))])}

    header_cells = [html.Th(COLUMN_LABELS.get(c, c.title()), style={"textAlign": "center" if c != "model" else "left", "fontSize": "0.85rem", "textTransform": "uppercase"}) for c in columns]
    thead = html.Thead(html.Tr(header_cells))

    rows = []
    for model in models:
        cells = []
        for col in columns:
            val = str(model.get(col, ""))
            if col == "rank":
                try:
                    cells.append(_rank_cell(int(val)))
                except ValueError:
                    cells.append(html.Td(val))
            elif col == "model":
                cells.append(html.Td(val, style={"fontWeight": "600", "fontSize": "0.9rem"}))
            else:
                cells.append(_score_cell(val, col in numeric_cols, scales.get(col)))
        rows.append(html.Tr(cells))

    tbody = html.Tbody(rows)

    return html.Table(
        [thead, tbody],
        className="table table-sm table-hover",
        style={"fontSize": "0.9rem", "marginBottom": "0", "borderCollapse": "separate", "borderSpacing": "0"},
    )


def _build_category_tab(category: str) -> html.Div:
    """Build content for a single benchmark category tab."""
    config = BENCHMARK_CATEGORIES[category]
    models = _load_benchmark_category(category)

    if not models:
        return html.Div(
            [
                html.H5(f"{config['label']}: sin datos", className="text-muted"),
                html.P("No se encontró el archivo de datos del benchmark. Ejecuta el ETL para generarlo."),
            ],
            className="p-3",
        )

    meta_items = []
    data_path = _benchmark_file(f"bridgebench_{category}.json")
    if os.path.exists(data_path):
        meta = json.loads(read_text(data_path))
        fetched = meta.get("fetched_at", "")
        if fetched:
            try:
                # The tab prints the hour of UTC, the clock the ETL writes ``fetched_at`` with: read_stamp() answers the instant there
                # whichever way the file says it (T-409).
                meta_items.append(f"Actualizado: {read_stamp(fetched).strftime('%Y-%m-%d %H:%M')}")
            except Exception:
                pass
        meta_items.append(f"Modelos: {len(models)}")

    meta_text = " · ".join(meta_items)
    source_link = html.A("BridgeBench.ai", href="https://www.bridgebench.ai/leaderboard", target="_blank", rel="noopener noreferrer", style={"color": "#6c757d"})

    return html.Div(
        [
            html.Div(
                [
                    html.H5(config["label"], className="mb-1", style={"fontWeight": "700"}),
                    html.P(config["description"], className="mb-1 text-muted", style={"fontSize": "0.85rem"}),
                    html.Small([source_link, " · ", meta_text], className="text-muted"),
                ],
                className="mb-3",
            ),
            html.Div(_build_table(models, category), style={"overflowX": "auto", "borderRadius": "8px", "border": "1px solid #dee2e6"}),
        ]
    )


def _safe_float(val) -> float:
    """Safely convert a value to float."""
    try:
        return float(val)
    except (ValueError, TypeError):
        return -1.0


def _render_bridgebench_section() -> html.Div:
    """Render the BridgeBench.ai section with summary cards and sub-tabs."""
    overall_models = _load_benchmark_category("overall")

    overall_leader = overall_models[0] if overall_models else None
    frontend_leader = max(overall_models, key=lambda m: _safe_float(m.get("frontend"))) if overall_models else None

    summary_cards = []
    if overall_leader:
        summary_cards.extend(
            [
                dbc.Card(
                    [
                        dbc.CardBody(
                            [
                                html.Small("Modelos clasificados", className="text-muted"),
                                html.H3(str(len(overall_models)), className="mb-0", style={"color": "#007bff"}),
                            ],
                            className="text-center py-2",
                        ),
                    ],
                    className="col-md-3 col-6 mb-2",
                ),
                dbc.Card(
                    [
                        dbc.CardBody(
                            [
                                html.Small("Líder general", className="text-muted"),
                                html.H6(overall_leader.get("model", "—"), className="mb-0", style={"fontWeight": "700"}),
                                html.Span(f"{overall_leader.get('overall', '—')} pts", className="badge bg-success"),
                            ],
                            className="text-center py-2",
                        ),
                    ],
                    className="col-md-3 col-6 mb-2",
                ),
                dbc.Card(
                    [
                        dbc.CardBody(
                            [
                                html.Small("Líder en Front End", className="text-muted"),
                                html.H6(frontend_leader.get("model", "—") if frontend_leader else "—", className="mb-0", style={"fontWeight": "700", "fontSize": "0.85rem"}),
                                html.Span(f"{frontend_leader.get('frontend', '—') if frontend_leader else '—'} pts", className="badge bg-info"),
                            ],
                            className="text-center py-2",
                        ),
                    ],
                    className="col-md-3 col-6 mb-2",
                ),
                dbc.Card(
                    [
                        dbc.CardBody(
                            [
                                html.Small("Fuente", className="text-muted"),
                                html.H6(html.A("BridgeBench.ai", href="https://www.bridgebench.ai/leaderboard", target="_blank"), className="mb-0"),
                                html.Span("Benchmarks de programación con IA", className="text-muted", style={"fontSize": "0.75rem"}),
                            ],
                            className="text-center py-2",
                        ),
                    ],
                    className="col-md-3 col-6 mb-2",
                ),
            ]
        )

    tab_children = []
    for cat_key, cat_config in BENCHMARK_CATEGORIES.items():
        tab_children.append(dbc.Tab(label=cat_config["label"], tab_id=f"benchmark-{cat_key}", children=[_build_category_tab(cat_key)]))

    return html.Div(
        [
            html.Div(
                [
                    html.H4("🏆 Benchmarks de programación con IA", className="mb-3", style={"fontWeight": "700"}),
                    dbc.Row(summary_cards) if summary_cards else None,
                ],
                className="mb-3",
            ),
            dbc.Tabs(tab_children, id="benchmark-category-tabs", active_tab="benchmark-overall", className="nav-justified"),
        ]
    )


# ═══════════════════════════════════════════════════════════════
# SECTION 2: Model leaderboard — OpenRouter, models.dev and LMArena, no key (model_leaderboard_etl.py)
# ═══════════════════════════════════════════════════════════════

LEADERBOARD_FILE = "model_leaderboard_latest.json"
ARENA_IMAGE_FILE = "arena_image_latest.json"
COMMUNITY_FILE = "llm_leaderboard.json"
ETL_COMMAND = "python -m src.etl.benchmarks.model_leaderboard_etl"

LEADERBOARD_CATEGORY_TABS = "leaderboard-category-tabs"
LEADERBOARD_SEARCH_ID = "leaderboard-llm-search"
LEADERBOARD_SORT_ID = "leaderboard-llm-sort"
LEADERBOARD_FILTER_ID = "leaderboard-llm-filter-open"
LEADERBOARD_BODY_ID = "leaderboard-llm-body"

LEADERBOARD_SEARCH_DEBOUNCE_MS = 400  # the search runs on the server: wait for a pause in typing
LLM_TABLE_LIMIT = 100  # rows shown: the top ones by the sort in force
LLM_HEADERS = ["#", "Modelo", "Creador", "Tipo", "Inteligencia", "Arena", "Precio entrada", "Precio salida", "Contexto", "Lanzamiento"]
LLM_SORT_OPTIONS: list[tuple[str, str]] = [  # (value, label), in the order the dropdown shows them
    ("intelligence_index", "Inteligencia"),
    ("arena", "Arena"),
    ("price_input_per_1m", "Precio de entrada ($/1M)"),
    ("price_output_per_1m", "Precio de salida ($/1M)"),
    ("context_length", "Contexto"),
    ("release_date", "Lanzamiento"),
    ("name", "Nombre"),
]
LLM_FILTER_OPTIONS: list[tuple[str, str]] = [("all", "Todos los modelos"), ("open", "Pesos abiertos"), ("proprietary", "Propietarios")]
# The attribution under each table, as one line of text (the line itself carries the links).
LLM_CREDITS = "Índice de Inteligencia: Artificial Analysis vía OpenRouter · Arena: LMArena (CC BY 4.0) · Precios y límites: OpenRouter y models.dev (MIT)"
ARENA_IMAGE_CREDITS = "Arena: LMArena (CC BY 4.0) · Precios por imagen: OpenRouter"
COMMUNITY_CREDITS = "Arena: LMArena (CC BY 4.0)"

_SORT_VALUES = frozenset(value for value, _ in LLM_SORT_OPTIONS)
_ASCENDING_SORTS = frozenset({"price_input_per_1m", "price_output_per_1m"})  # cheapest first; every other sort puts the highest first
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
_DAY = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_NON_DIGIT = re.compile(r"\D")
_CELL_STYLE = {"fontSize": "0.85rem"}
# A model's name keeps its line (T-316): on a phone the ten columns of the LLM board squeezed it into four lines of
# a word each. Unbroken, it widens the table, and the table then scrolls sideways in its box, as a responsive one does.
_NAME_STYLE = {"fontWeight": "600", "whiteSpace": "nowrap", **_CELL_STYLE}
_MUTED_CELL = {"textAlign": "center", "fontSize": "0.85rem", "color": "#6c757d"}
_HEADER_STYLE = {"textAlign": "center", "fontSize": "0.78rem", "textTransform": "uppercase", "whiteSpace": "nowrap"}


# --- files and formatters -------------------------------------------------------------------------------


def _load_json_file(name: str) -> dict[str, Any]:
    """Read ``data/benchmarks/<name>`` through ``get_data_path``.

    A missing file (the ETL has not run yet) reads as empty and logs nothing. One that cannot be read, is not JSON or
    is not a JSON object logs exactly one WARNING, naming it, and reads as empty: its section shows the placeholder.
    """
    try:
        data = json.loads(read_text(_benchmark_file(name)))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("Benchmarks: %s could not be read (%s); its section shows no data.", name, error_text(exc))
        return {}
    if not isinstance(data, dict):
        logger.warning("Benchmarks: %s is not a JSON object; its section shows no data.", name)
        return {}
    return data


def _load_leaderboard() -> dict[str, Any]:
    """The model leaderboard (``model_leaderboard_latest.json``): one row per text model OpenRouter routes."""
    return _load_json_file(LEADERBOARD_FILE)


def _load_arena_image() -> dict[str, Any]:
    """LMArena's text-to-image board (``arena_image_latest.json``)."""
    return _load_json_file(ARENA_IMAGE_FILE)


def _load_community_leaderboard() -> dict[str, Any]:
    """LMArena's text boards (``llm_leaderboard.json``): the file name the community section has always read."""
    return _load_json_file(COMMUNITY_FILE)


def _fmt_score(val) -> str:
    """Format a benchmark score for display."""
    if val is None:
        return "—"
    try:
        f = float(val)
        if f == int(f):
            return str(int(f))
        return f"{f:.1f}"
    except (ValueError, TypeError):
        return "—"


def _fmt_price(val) -> str:
    """Format a price per 1M tokens for display."""
    if val is None:
        return "—"
    try:
        f = float(val)
        if f == 0:
            return "Gratis"
        if f >= 100:
            return f"${f:.0f}"
        if f >= 1:
            return f"${f:.2f}"
        return f"${f:.4f}"
    except (ValueError, TypeError):
        return "—"


def _fmt_number(value: Any, decimals: int = 0) -> str:
    """A number as the dashboard writes it: decimal comma and thousands point (``1.539``, ``71,3``); the dash when there is none."""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (ValueError, TypeError):
        return "—"
    if not math.isfinite(number):
        return "—"
    whole, _, fraction = f"{number:,.{decimals}f}".partition(".")
    whole = whole.replace(",", ".")
    return f"{whole},{fraction}" if fraction else whole


def _fmt_compact(value: float, unit: str, decimals: int) -> str:
    """``2.9`` as ``2,9 M`` and ``1.0`` as ``1 M``: the zeros at the end go, the unit stands a space apart."""
    text = _fmt_number(value, decimals)
    while text.endswith("0"):
        text = text[:-1]
    return (text[:-1] if text.endswith(",") else text) + " " + unit


def _fmt_tokens(value: Any) -> str:
    """A context length in tokens, compact and as the Skills tab writes its counts: ``1 M``, ``1,05 M``, ``262,1 K``, ``131.072``."""
    if value is None or isinstance(value, bool):
        return "—"
    try:
        number = float(value)
    except (ValueError, TypeError):
        return "—"
    if not math.isfinite(number) or number < 0:
        return "—"
    if number >= 1_000_000:
        return _fmt_compact(number / 1_000_000, "M", 2)
    if number >= 10_000:
        return _fmt_compact(number / 1_000, "K", 1)
    return _fmt_number(number)


def _creator_name(model: dict[str, Any]) -> str:
    """The creator as OpenRouter spells it in the model's name (``Anthropic``, ``Thinking Machines``); else its creator id."""
    name = str(model.get("name") or "")
    prefix = name.split(": ", 1)[0].strip() if ": " in name else ""
    if prefix:
        return prefix
    creator = model.get("creator")
    return str(creator) if creator else "—"


_LICENSE_WORDS = {"Proprietary": "Propietaria", "Open": "Abierta"}


def _license_name(value: Any) -> str:
    """A licence as LMArena names it (``MIT``, ``Apache 2.0``); its two generic English words read in Spanish."""
    text = str(value) if value else ""
    return _LICENSE_WORDS.get(text, text) or "—"


def _text_cell(value: Any) -> html.Td:
    """A source's own text in the muted tone of the secondary columns (an organisation id, a licence)."""
    return html.Td(value if value not in (None, "") else "—", className="text-muted", style=_CELL_STYLE)


def _fmt_day(value: Any) -> str:
    """A full ISO date as the dashboard writes a new one (``29 nov 2026``, ``1 dic 2026``).

    A partial date (models.dev writes ``2026-10`` when the day is unknown) is shown as it comes; nothing, as the dash.
    """
    if not value:
        return "—"
    text = str(value)[:10]
    match = _DAY.fullmatch(text)
    if not match:
        return str(value)
    year, month, day = int(match[1]), int(match[2]), int(match[3])
    return f"{day} {_MONTHS[month - 1]} {year}" if 1 <= month <= 12 else str(value)


def _count_models(count: int) -> str:
    """How many models there are, agreeing in number: "1 modelo" or "6 modelos"."""
    return f"{count} modelo" if count == 1 else f"{count} modelos"


def _place(rank: Any) -> str:
    """A board's place: a medal for the first three, the number, or the dash."""
    return _MEDALS.get(rank, str(rank)) if rank is not None else "—"


# --- pieces of the layout --------------------------------------------------------------------------------


def _table(columns: list[str], rows: list[html.Tr]) -> html.Div:
    """A table in the tab's style, in a box of its own that scrolls when the table is long."""
    header = html.Thead(html.Tr([html.Th(column, style=_HEADER_STYLE) for column in columns], className="table-light"))
    table = dbc.Table([header, html.Tbody(rows)], bordered=True, hover=True, responsive=True, size="sm", className="align-middle mb-0")
    return html.Div(table, style={"maxHeight": "65vh", "overflowY": "auto"})


def _credits(children: list[Any]) -> html.Small:
    """The attribution under a table. CC BY 4.0 makes it a condition: it never goes."""
    return html.Small(children, className="text-muted d-block mt-2", style={"fontSize": "0.8rem"})


def _link(text: str, url: str) -> html.A:
    return html.A(text, href=url, target="_blank", rel="noopener noreferrer")


def _llm_credits_line() -> list[Any]:
    return [
        "Índice de Inteligencia: Artificial Analysis vía ",
        _link("OpenRouter", "https://openrouter.ai/models"),
        " · Arena: ",
        _link("LMArena", "https://lmarena.ai"),
        " (CC BY 4.0) · Precios y límites: OpenRouter y ",
        _link("models.dev", "https://models.dev"),
        " (MIT)",
    ]


def _arena_image_credits_line() -> list[Any]:
    return ["Arena: ", _link("LMArena", "https://lmarena.ai"), " (CC BY 4.0) · Precios por imagen: ", _link("OpenRouter", "https://openrouter.ai/models")]


def _community_credits_line() -> list[Any]:
    return ["Arena: ", _link("LMArena", "https://lmarena.ai"), " (CC BY 4.0)"]


def _command_line(command: str) -> html.Code:
    """A command on its own line, in the primary colour. A phone wraps it only after a dot (``wbr`` is a place to wrap and nothing to copy), never inside a word as Bootstrap lets ``code`` do."""
    pieces: list[Any] = []
    for piece in re.split(r"(?<=\.)", command):
        pieces += ([html.Wbr()] if pieces else []) + [piece]
    return html.Code(pieces, className="text-primary d-block", style={"wordBreak": "normal", "overflowWrap": "normal"})


def _render_no_data(title: str) -> html.Div:
    """The placeholder of a section whose file is not there yet: the ETL to run, and that it needs no key."""
    return html.Div(
        [
            icon("database", "me-2", style={"fontSize": "2rem", "color": "#6c757d"}),
            html.H5(f"{title}: sin datos", className="mt-2 text-muted"),
            html.P(["Ejecuta el ETL para rellenarlo:", _command_line(ETL_COMMAND)], className="text-muted mb-1"),
            html.P("No necesita ninguna clave.", className="text-muted mb-0", style={"fontSize": "0.85rem"}),
        ],
        className="text-center p-5",
    )


def _count_card(label: str, value: Any, color: str, width: str = "col-md-2 col-6") -> dbc.Card:
    return dbc.Card(
        [dbc.CardBody([html.Small(label, className="text-muted"), html.H3(str(value), className="mb-0", style={"color": color})], className="text-center py-2")],
        className=f"{width} mb-2",
    )


def _model_card(label: str, name: Any, badge: str | None, width: str = "col-md-2 col-6") -> dbc.Card:
    """A card naming a model and what it scored; without one to name (an empty board) the dash and no score."""
    body: list[Any] = [html.Small(label, className="text-muted"), html.H6(name or "—", className="mb-0" if badge is None else "mb-1", style={"fontWeight": "700", "fontSize": "0.8rem"})]
    if badge is not None:
        body.append(html.Span(badge, className="badge bg-primary"))
    return dbc.Card([dbc.CardBody(body, className="text-center py-2")], className=f"{width} mb-2")


def _published_line(published: Any) -> html.Small | None:
    """When the board was published, as the rows say; nothing when they do not say."""
    return html.Small(f"Publicado: {_fmt_day(published)}", className="text-muted d-block") if published else None


def _newest_published(rows: list[dict[str, Any]]) -> Any:
    """The newest ``leaderboard_publish_date`` the rows carry: a board's date, never the date of the file."""
    dates = [str(row["leaderboard_publish_date"]) for row in rows if row.get("leaderboard_publish_date")]
    return max(dates) if dates else None


def _dropdown(options: list[tuple[str, str]], value: str, **kwargs: Any) -> dcc.Dropdown:
    """A dropdown of the tab, with its words in Spanish; a caller may pass any other prop of the component."""
    return dcc.Dropdown(options=[{"label": label, "value": option} for option, label in options], value=value, clearable=False, labels=DROPDOWN_LABELS, **kwargs)


# --- the LLM table ---------------------------------------------------------------------------------------


def _arena_overall(model: dict[str, Any]) -> dict[str, Any] | None:
    """The model's place on the Arena's general board, or None when it has none."""
    overall = (model.get("arena") or {}).get("overall")
    return overall if isinstance(overall, dict) else None


def _arena_rating(model: dict[str, Any]) -> Any:
    """The model's rating on the general board, or None when it has none."""
    overall = _arena_overall(model)
    return overall.get("rating") if overall else None


def _filter_models(models: list[dict[str, Any]], search: str | None, filter_open: str | None = "all") -> list[dict[str, Any]]:
    """The rows that match the search box (name and creator) and the open-weights filter."""
    if filter_open == "open":
        models = [model for model in models if model.get("open_weights")]
    elif filter_open == "proprietary":
        models = [model for model in models if not model.get("open_weights")]
    return filter_content((search or "").strip(), models, ["name", "creator"])


def _sort_number(model: dict[str, Any], sort_by: str) -> float | tuple[float, float] | None:
    """What a sort orders by: the field itself, the Arena rating with its votes, or a date as a number (``2026-10`` is ``20261000``)."""
    if sort_by == "arena":
        overall = _arena_overall(model) or {}
        return None if overall.get("rating") is None else (float(overall["rating"]), float(overall.get("votes") or 0))
    if sort_by == "release_date":
        digits = _NON_DIGIT.sub("", str(model.get("release_date") or "")[:10])
        return float(digits.ljust(8, "0")) if digits else None
    value = model.get(sort_by)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _sort_models(models: list[dict[str, Any]], sort_by: str | None) -> list[dict[str, Any]]:
    """The rows by the sort in force.

    Alphabetical first, so a tie keeps the name order (the sort is stable). A row without the field comes last,
    whatever the sort. An unknown sort is the default one.
    """
    ordered = sorted(models, key=lambda model: str(model.get("name") or "").lower())
    sort_by = sort_by if sort_by in _SORT_VALUES else "intelligence_index"
    if sort_by == "name":
        return ordered
    sign = 1 if sort_by in _ASCENDING_SORTS else -1

    def key(model: dict[str, Any]) -> tuple[int, float, float]:
        number = _sort_number(model, sort_by)
        if number is None:
            return (1, 0.0, 0.0)
        return (0, sign * number[0], sign * number[1]) if isinstance(number, tuple) else (0, sign * number, 0.0)

    return sorted(ordered, key=key)


def _index_cell(value: Any) -> html.Td:
    """The Intelligence Index in bold, or the dash when the model has none."""
    if value is None:
        return html.Td("—", style=_MUTED_CELL)
    return html.Td(html.Span(_fmt_number(value, 1), className="fw-bold"), style={"textAlign": "center", **_CELL_STYLE}, title="Índice de Inteligencia de Artificial Analysis")


def _arena_cell(model: dict[str, Any]) -> html.Td:
    """The Arena rating of the general board in bold, with its votes under it, or the dash."""
    overall = _arena_overall(model)
    if not overall or overall.get("rating") is None:
        return html.Td("—", style=_MUTED_CELL)
    lines: list[Any] = [html.Span(_fmt_number(overall["rating"]), className="fw-bold")]
    if overall.get("votes") is not None:
        lines += [html.Br(), html.Small(f"{_fmt_number(overall['votes'])} votos", className="text-muted", style={"whiteSpace": "nowrap"})]
    return html.Td(lines, style={"textAlign": "center", **_CELL_STYLE}, title="Puntuación ELO en la clasificación general de la arena de LMArena")


def _price_cell(value: Any, title: str = "USD por millón de tokens") -> html.Td:
    return html.Td(_fmt_price(value) if value is not None else "—", style={"textAlign": "end", **_CELL_STYLE}, title=title)


def _rating_cell(category: dict[str, Any] | None) -> html.Td:
    """A board's rating in bold, or the dash when the model is not on that board."""
    rating = (category or {}).get("rating")
    if rating is None:
        return html.Td("—", style=_MUTED_CELL)
    return html.Td(html.Span(_fmt_number(rating), className="fw-bold"), style={"textAlign": "center", **_CELL_STYLE})


def _build_llm_leaderboard_table(models: list[dict[str, Any]]) -> html.Div:
    """The table of the rows given, already filtered and sorted: each numbered by its place in the view."""
    rows: list[html.Tr] = []
    for position, model in enumerate(models, start=1):
        open_weights = bool(model.get("open_weights"))
        rows.append(
            html.Tr(
                [
                    html.Td(str(position), style=_MUTED_CELL),
                    html.Td(model.get("name") or "—", style=_NAME_STYLE),
                    html.Td(_creator_name(model), style={**_CELL_STYLE}, className="text-muted"),
                    html.Td(
                        html.Span("Abiertos" if open_weights else "Propietario", className="badge bg-success" if open_weights else "badge bg-secondary", style={"fontSize": "0.7rem"}),
                        style={"textAlign": "center"},
                    ),
                    _index_cell(model.get("intelligence_index")),
                    _arena_cell(model),
                    _price_cell(model.get("price_input_per_1m")),
                    _price_cell(model.get("price_output_per_1m")),
                    html.Td(_fmt_tokens(model.get("context_length")), style={"textAlign": "end", **_CELL_STYLE}),
                    html.Td(_fmt_day(model.get("release_date")), style={"textAlign": "end", **_CELL_STYLE}),
                ]
            )
        )
    return _table(LLM_HEADERS, rows)


def _build_llm_leaderboard_body(leaderboard: dict[str, Any], search: str | None = "", sort_by: str | None = "intelligence_index", filter_open: str | None = "all") -> list[Any]:
    """What goes under the controls: the count, the table of the top ``LLM_TABLE_LIMIT`` by the sort in force (or why
    there is none) and the credits. The layout draws the first page with it and the callback redraws it."""
    models = _sort_models(_filter_models(leaderboard.get("models") or [], search, filter_open or "all"), sort_by or "intelligence_index")
    if not models:
        return [html.Div("Ningún modelo coincide con el filtro actual.", className="text-muted p-3"), _credits(_llm_credits_line())]
    shown = models[:LLM_TABLE_LIMIT]
    count = f"Mostrando {len(shown)} de {_count_models(len(models))}" if len(models) > len(shown) else _count_models(len(models))
    return [html.Small(count, className="text-muted d-block mb-1"), _build_llm_leaderboard_table(shown), _credits(_llm_credits_line())]


def _build_llm_cards(models: list[dict[str, Any]]) -> dbc.Row:
    """Six cards over the whole file: how many models, how many scored, open and proprietary, and the best of each board."""
    scored = [model for model in models if model.get("intelligence_index") is not None]
    on_arena = [model for model in models if _arena_rating(model) is not None]
    open_count = sum(1 for model in models if model.get("open_weights"))
    best_index = max(scored, key=lambda model: model["intelligence_index"]) if scored else None
    best_arena = max(on_arena, key=_arena_rating) if on_arena else None
    return dbc.Row(
        [
            _count_card("Modelos en total", len(models), "#6f42c1"),
            _count_card("Con puntuación", len(scored), "#007bff"),
            _count_card("Pesos abiertos", open_count, "#28a745"),
            _count_card("Propietarios", len(models) - open_count, "#6c757d"),
            _model_card("Mejor inteligencia", best_index.get("name") if best_index else None, _fmt_number(best_index["intelligence_index"], 1) if best_index else None),
            _model_card("Mejor en Arena", best_arena.get("name") if best_arena else None, _fmt_number(_arena_rating(best_arena)) if best_arena else None),
        ],
        className="mb-3",
    )


def _render_llm_leaderboard_section(leaderboard: dict[str, Any] | None = None) -> html.Div:
    """The LLM table: the cards over the whole file, the controls (always in the page) and the view under them."""
    leaderboard = _load_leaderboard() if leaderboard is None else leaderboard
    models = leaderboard.get("models") or []
    if not models:
        return _render_no_data("🤖 Ranking de LLM")
    controls = dbc.Row(
        [
            dbc.Col(create_search_input(LEADERBOARD_SEARCH_ID, placeholder="Buscar en el ranking…", clear_button=False, debounce=LEADERBOARD_SEARCH_DEBOUNCE_MS), md=4),
            dbc.Col(_dropdown(LLM_SORT_OPTIONS, "intelligence_index", id=LEADERBOARD_SORT_ID, className="mb-3"), md=4),
            dbc.Col(_dropdown(LLM_FILTER_OPTIONS, "all", id=LEADERBOARD_FILTER_ID, className="mb-3"), md=4),
        ],
        className="mb-2",
    )
    return html.Div([_build_llm_cards(models), controls, html.Div(_build_llm_leaderboard_body(leaderboard), id=LEADERBOARD_BODY_ID)])


# --- the image arena ------------------------------------------------------------------------------------


def _image_board_rows(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The board by its own order: the place first, then the votes."""
    return sorted(models, key=lambda model: (model.get("rank") is None, model.get("rank") or 0, -(model.get("votes") or 0), str(model.get("model_name") or "")))


def _build_arena_image_table(models: list[dict[str, Any]]) -> html.Div:
    """The image board: ``#, Modelo, Organización, Licencia, Arena ELO, Votos``, and ``Precio por imagen`` where a price is known."""
    models = _image_board_rows(models)
    show_price = any(model.get("price_per_image") is not None for model in models)
    rows: list[html.Tr] = []
    for model in models:
        cells: list[html.Td] = [
            html.Td(_place(model.get("rank")), style=_MUTED_CELL),
            html.Td(model.get("model_name") or "—", style=_NAME_STYLE),
            _text_cell(model.get("organization")),
            html.Td(_license_name(model.get("license")), className="text-muted", style=_CELL_STYLE),
            _rating_cell(model),
            html.Td(_fmt_number(model.get("votes")) if model.get("votes") is not None else "—", style={"textAlign": "end", **_CELL_STYLE}),
        ]
        if show_price:
            cells.append(_price_cell(model.get("price_per_image"), "USD por imagen"))
        rows.append(html.Tr(cells))
    return _table(["#", "Modelo", "Organización", "Licencia", "Arena ELO", "Votos"] + (["Precio por imagen"] if show_price else []), rows)


def _render_arena_image_section(data: dict[str, Any] | None = None) -> html.Div:
    """LMArena's text-to-image arena, with the leader, the price of an image where OpenRouter has one, and what the arena is not."""
    data = _load_arena_image() if data is None else data
    models = _image_board_rows(data.get("models") or [])
    if not models:
        return _render_no_data("🎨 Arena de imagen")
    leader = models[0]
    with_price = sum(1 for model in models if model.get("price_per_image") is not None)
    cards = dbc.Row(
        [
            _count_card("Modelos en total", len(models), "#6f42c1", "col-md-4 col-12"),
            _model_card("Líder de la arena", leader.get("model_name"), f"ELO {_fmt_number(leader.get('rating'))}", "col-md-4 col-12"),
            _count_card("Con precio por imagen", with_price, "#28a745", "col-md-4 col-12"),
        ],
        className="mb-3",
    )
    header = html.Div(
        [
            html.H5("🎨 Arena de imagen", className="mb-1", style={"fontWeight": "700"}),
            html.P("Puntuación ELO de la arena de texto a imagen de LMArena: qué modelo prefieren los votos.", className="mb-1 text-muted", style={"fontSize": "0.85rem"}),
            _published_line(_newest_published(models)),
        ],
        className="mb-3",
    )
    no_ranking = html.Small(
        "No hay clasificación de calidad ni de alineación: la arena solo ordena los modelos por las preferencias de los votos.", className="text-muted d-block mt-2", style={"fontSize": "0.8rem"}
    )
    return html.Div([header, cards, _build_arena_image_table(models), no_ranking, _credits(_arena_image_credits_line())])


def _render_model_leaderboard_section() -> html.Div:
    """The top-level tab: the LLM table and the image arena under two subtabs."""
    leaderboard = _load_leaderboard()
    header: list[Any] = [
        html.H4("📊 Ranking de modelos", className="mb-1", style={"fontWeight": "700"}),
        html.P("Inteligencia, arena, precios, contexto y lanzamiento de los modelos de texto que enruta OpenRouter.", className="text-muted mb-1", style={"fontSize": "0.9rem"}),
    ]
    if leaderboard.get("models") and leaderboard.get("fetched_at"):
        header.append(html.Small(f"Última actualización: {_fmt_day(leaderboard['fetched_at'])}", className="text-muted d-block"))
    return html.Div(
        [
            html.Div(header, className="mb-3"),
            dbc.Tabs(
                [
                    dbc.Tab(label="🤖 Ranking de LLM", tab_id="leaderboard-llm", children=[_render_llm_leaderboard_section(leaderboard)]),
                    dbc.Tab(label="🎨 Arena de imagen", tab_id="leaderboard-image", children=[_render_arena_image_section()]),
                ],
                id=LEADERBOARD_CATEGORY_TABS,
                active_tab="leaderboard-llm",
                className="mb-3",
            ),
        ]
    )


# ═══════════════════════════════════════════════════════════════
# Community LLM Leaderboard (the LMArena text boards)
# ═══════════════════════════════════════════════════════════════

ARENA_HEADERS = ["#", "Modelo", "Organización", "Licencia", "Arena", "Votos", "Programación", "Matemáticas"]


def _category(entry: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The entry's row on one board (``overall``, ``coding``, ``math``), or None when it is not on it."""
    category = (entry.get("categories") or {}).get(name)
    return category if isinstance(category, dict) else None


def _arena_rows(scores: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries of the general board by their place, then the ones only a category board lists, by name."""
    return sorted(scores, key=lambda entry: (entry.get("rank") is None, entry.get("rank") or 0, str(entry.get("model") or "")))


def _rates_anything(scores: list[dict[str, Any]]) -> bool:
    """Whether any entry carries a rating on a board. One that carries none is the file of the retired source (MT-bench and MMLU columns), still on disk until the ETL's first successful fetch rewrites it: the placeholder says what to run where rows of empty cells would say nothing."""
    return any(_category(entry, name) for entry in scores for name in ("overall", "coding", "math"))


def _build_arena_table(scores: list[dict[str, Any]]) -> html.Div:
    """The Arena table: the general board, and the coding and math rating of each model that is on those boards."""
    rows: list[html.Tr] = []
    for entry in _arena_rows(scores):
        overall = _category(entry, "overall") or {}
        rows.append(
            html.Tr(
                [
                    html.Td(_place(entry.get("rank")), style=_MUTED_CELL),
                    html.Td(entry.get("model") or "—", style=_NAME_STYLE),
                    _text_cell(entry.get("organization")),
                    html.Td(_license_name(entry.get("license")), className="text-muted", style=_CELL_STYLE),
                    _rating_cell(overall),
                    html.Td(_fmt_number(overall["votes"]) if overall.get("votes") is not None else "—", style={"textAlign": "end", **_CELL_STYLE}),
                    _rating_cell(_category(entry, "coding")),
                    _rating_cell(_category(entry, "math")),
                ]
            )
        )
    return _table(ARENA_HEADERS, rows)


def _render_community_leaderboard_section(data: dict[str, Any] | None = None) -> html.Div:
    """The community section: LMArena's text boards from the live dataset, with the date the board was published."""
    data = _load_community_leaderboard() if data is None else data
    scores = _arena_rows(data.get("scores") or [])
    if not scores or not _rates_anything(scores):
        return _render_no_data("🌐 Ranking comunitario de LLM")

    on_overall = sum(1 for entry in scores if entry.get("rank") is not None)
    board_size = data.get("board_size")
    cards = dbc.Row(
        [
            _count_card("Modelos en la tabla", len(scores), "#6f42c1", "col-md-4 col-6"),
            _count_card("En la clasificación general", f"{on_overall} de {board_size}" if board_size else str(on_overall), "#28a745", "col-md-4 col-6"),
            _count_card("Con modelo en OpenRouter", sum(1 for entry in scores if entry.get("openrouter_id")), "#007bff", "col-md-4 col-6"),
        ],
        className="mb-3",
    )
    header = html.Div(
        [
            html.H4("🌐 Ranking comunitario de LLM", className="mb-1", style={"fontWeight": "700"}),
            html.P("Clasificación de LMArena por los votos de la arena: general, programación y matemáticas.", className="mb-1 text-muted", style={"fontSize": "0.9rem"}),
            _published_line(_newest_published(scores)),
        ],
        className="mb-3",
    )
    return html.Div([header, cards, _build_arena_table(scores), _credits(_community_credits_line())])


# ═══════════════════════════════════════════════════════════════
# LiveBench (livebench.ai)
# ═══════════════════════════════════════════════════════════════


def _load_livebench() -> dict[str, Any]:
    """Load the LiveBench leaderboard JSON.

    Returns an empty dict when the file is absent (the ETL has not run yet).
    """
    data_path = _benchmark_file("livebench_latest.json")
    if not os.path.exists(data_path):
        return {}
    try:
        return json.loads(read_text(data_path))
    except (OSError, json.JSONDecodeError):
        return {}


def _fmt_cost(val) -> str:
    """Format a per-successful-task cost as a dollar string."""
    if val is None:
        return "—"
    try:
        return f"${float(val):.3f}"
    except (ValueError, TypeError):
        return "—"


# The LiveBench categories as the table headers say them, in Spanish. LiveBench renames them from one release to
# the next, so one not named here is shown with its key in words rather than dropped.
_LIVEBENCH_CATEGORIES = {
    "overall": "General",
    "reasoning": "Razonamiento",
    "coding": "Programación",
    "agentic_coding": "Programación agéntica",
    "agentic": "Agéntico",
    "mathematics": "Matemáticas",
    "data_analysis": "Análisis de datos",
    "language_comprehension": "Comprensión del lenguaje",
    "instruction_following": "Seguimiento de instrucciones",
    "design": "Diseño",
    "browser_use": "Uso del navegador",
    "research": "Investigación",
}


def _category_label(key: str) -> str:
    """The name of a LiveBench category as the table header says it; the key in words for one not named above."""
    return _LIVEBENCH_CATEGORIES.get(key) or key.replace("_", " ").title()


def _build_livebench_table(models: list[dict[str, Any]], categories: list[str]) -> html.Div:
    """Build a styled table of LiveBench per-category scores."""
    header = html.Tr(
        [
            html.Th("#", className="text-end"),
            html.Th("Modelo"),
            # A header cell each: as bare strings they rendered as loose text in the row, without the header style
            *[html.Th(_category_label(c), className="text-end") for c in categories],
            html.Th("Coste / tarea", className="text-end"),
        ],
        className="table-light",
    )

    rows: list[html.Tr] = []
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    for item in models:
        rank = item.get("rank")
        badge = medals.get(rank, str(rank)) if rank is not None else ""
        rows.append(
            html.Tr(
                [
                    html.Td(badge, className="text-end fw-bold"),
                    html.Td(item.get("model", "—")),
                    *[html.Td(_fmt_score(item.get(c)), className="text-end") for c in categories],
                    html.Td(_fmt_cost(item.get("cost_per_successful_task")), className="text-end"),
                ]
            )
        )

    return html.Div(
        dbc.Table(
            [html.Thead(header), html.Tbody(rows)],
            bordered=True,
            hover=True,
            responsive=True,
            size="sm",
            className="align-middle",
        ),
        style={"maxHeight": "60vh", "overflowY": "auto"},
    )


def _render_livebench_section() -> html.Div:
    """Render the LiveBench leaderboard section."""
    data = _load_livebench()
    if not data:
        return html.Div(
            [
                html.H4("🧪 LiveBench", className="mb-1", style={"fontWeight": "700"}),
                html.Div(
                    [
                        icon("database", "me-2", style={"fontSize": "2rem", "color": "#6c757d"}),
                        html.H5("Aún no hay datos de benchmarks", className="mt-2"),
                        html.P(
                            [
                                "Ejecuta el ETL para rellenarlo: ",
                                html.Code("uv run python -m src.etl.benchmarks.livebench_etl", className="text-primary"),
                            ],
                            className="text-muted mb-0",
                        ),
                    ],
                    className="text-center p-5",
                ),
            ],
            className="p-3",
        )

    models = data.get("models", [])
    categories = data.get("categories", [])
    # The ETL writes "release": null when the page names none: the dash, never the word "None"
    release = data.get("release") or "—"
    fetched_at = data.get("fetched_at", "")
    top_model = models[0] if models else None

    summary_cards = dbc.Row(
        [
            dbc.Col(dbc.Card(dbc.CardBody([html.H6(f"{len(models)}", className="mb-0 text-primary"), html.Small("Modelos clasificados", className="text-muted")]), className="text-center shadow-sm"), width=4),
            dbc.Col(
                dbc.Card(dbc.CardBody([html.H6(str(release), className="mb-0 text-info", style={"fontSize": "1rem"}), html.Small("Versión", className="text-muted")]), className="text-center shadow-sm"), width=4
            ),
            dbc.Col(
                dbc.Card(
                    dbc.CardBody(
                        [
                            html.H6(top_model.get("model", "—") if top_model else "—", className="mb-0 text-success", style={"fontSize": "1rem"}),
                            html.Small(f"Líder general · {_fmt_score(top_model.get('overall')) if top_model else '—'}", className="text-muted"),
                        ]
                    ),
                    className="text-center shadow-sm",
                ),
                width=4,
            ),
        ],
        className="mb-3",
    )

    source_link = html.A("livebench.ai", href="https://livebench.ai/", target="_blank", rel="noopener noreferrer", style={"color": "#6c757d"})

    return html.Div(
        [
            html.Div(
                [
                    html.H4("🧪 LiveBench", className="mb-1", style={"fontWeight": "700"}),
                    html.P(
                        [
                            "Benchmark de LLM sin contaminación: puntuaciones por categoría en razonamiento, programación, programación agéntica, matemáticas y más. ",
                            html.Small([source_link, f" · Última actualización: {fetched_at[:10]}" if fetched_at else ""], className="text-muted"),
                        ],
                        className="text-muted mb-3",
                        style={"fontSize": "0.9rem"},
                    ),
                ]
            ),
            summary_cards,
            _build_livebench_table(models, categories),
        ]
    )


# ═══════════════════════════════════════════════════════════════
# OpenRouter New Models (openrouter.ai public catalog)
# ═══════════════════════════════════════════════════════════════


def _load_openrouter_models() -> dict[str, Any]:
    """Load the OpenRouter models snapshot JSON.

    Returns an empty dict when the file is absent (the ETL has not run yet).
    """
    data_path = _benchmark_file("openrouter_models_latest.json")
    if not os.path.exists(data_path):
        return {}
    try:
        return json.loads(read_text(data_path))
    except (OSError, json.JSONDecodeError):
        return {}


def _fmt_context(val) -> str:
    """Format a context length in tokens compactly (e.g. ``1.0M``, ``256K``)."""
    if val is None:
        return "—"
    try:
        n = int(val)
    except (ValueError, TypeError):
        return "—"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}K"
    return f"{n:,}"


def _fmt_date(iso: str | None) -> str:
    """Format an ISO timestamp as ``YYYY-MM-DD`` (blank when missing)."""
    if not iso:
        return "—"
    return iso[:10]


def _new_models_count(count: int) -> str:
    """How many new models there are, agreeing in number: "1 modelo nuevo" or "3 modelos nuevos"."""
    return f"{count} modelo nuevo" if count == 1 else f"{count} modelos nuevos"


def _build_new_models_table(new_models: list[dict[str, Any]]) -> html.Div:
    """Build a styled table of newly detected OpenRouter models."""
    header = html.Tr(
        [
            html.Th("Modelo"),
            html.Th("ID"),
            html.Th("Contexto", className="text-end"),
            html.Th("$/Mtok entrada", className="text-end"),
            html.Th("$/Mtok salida", className="text-end"),
            html.Th("Fecha", className="text-end"),
        ],
        className="table-light",
    )

    rows: list[html.Tr] = []
    for item in new_models:
        rows.append(
            html.Tr(
                [
                    html.Td(item.get("name", "—"), style={"fontWeight": "600", "whiteSpace": "nowrap"}),
                    html.Td(item.get("id", "—"), style={"fontSize": "0.8rem", "color": "#495057"}),
                    html.Td(_fmt_context(item.get("context_length")), className="text-end"),
                    html.Td(_fmt_price(item.get("prompt_price_per_mtok")), className="text-end"),
                    html.Td(_fmt_price(item.get("completion_price_per_mtok")), className="text-end"),
                    html.Td(_fmt_date(item.get("first_seen")), className="text-end"),
                ]
            )
        )

    return html.Div(
        dbc.Table(
            [html.Thead(header), html.Tbody(rows)],
            bordered=True,
            hover=True,
            responsive=True,
            size="sm",
            className="align-middle",
        ),
        style={"maxHeight": "60vh", "overflowY": "auto"},
    )


def _render_openrouter_new_models_section() -> html.Div:
    """Render the OpenRouter "new models" feed section."""
    data = _load_openrouter_models()
    if not data:
        return html.Div(
            [
                html.H4("🆕 Modelos nuevos", className="mb-1", style={"fontWeight": "700"}),
                html.Div(
                    [
                        icon("database", "me-2", style={"fontSize": "2rem", "color": "#6c757d"}),
                        html.H5("Aún no hay datos de benchmarks", className="mt-2"),
                        html.P(
                            [
                                "Ejecuta el ETL para rellenarlo: ",
                                html.Code("uv run python -m src.etl.benchmarks.openrouter_models_etl", className="text-primary"),
                            ],
                            className="text-muted mb-0",
                        ),
                    ],
                    className="text-center p-5",
                ),
            ],
            className="p-3",
        )

    new_models = data.get("new_models", [])
    total_models = data.get("total_models", 0)
    tracked_since = data.get("tracked_since", "")
    fetched_at = data.get("generated_at", "")

    source_link = html.A("openrouter.ai/models", href="https://openrouter.ai/models", target="_blank", rel="noopener noreferrer", style={"color": "#6c757d"})

    summary_cards = dbc.Row(
        [
            dbc.Col(dbc.Card(dbc.CardBody([html.H6(f"{len(new_models)}", className="mb-0 text-primary"), html.Small("Modelos nuevos", className="text-muted")]), className="text-center shadow-sm"), width=4),
            dbc.Col(
                dbc.Card(dbc.CardBody([html.H6(f"{total_models}", className="mb-0 text-success"), html.Small("Modelos en el catálogo", className="text-muted")]), className="text-center shadow-sm"), width=4
            ),
            dbc.Col(
                dbc.Card(
                    dbc.CardBody([html.H6(_fmt_date(tracked_since) or "—", className="mb-0 text-info", style={"fontSize": "1rem"}), html.Small("Seguimiento desde", className="text-muted")]),
                    className="text-center shadow-sm",
                ),
                width=4,
            ),
        ],
        className="mb-3",
    )

    body: html.Div
    if new_models:
        body = _build_new_models_table(new_models)
    else:
        body = html.Div(
            [
                icon("sprout", "me-2", style={"fontSize": "1.5rem", "color": "#28a745"}),
                html.H5("No hay modelos nuevos desde la línea base", className="mt-2 mb-1"),
                html.P(
                    [
                        f"La primera ejecución estableció la línea base: los {total_models} modelos del catálogo actual se marcaron como vistos. ",
                        "Los modelos que OpenRouter añada a su listado después de esa ejecución aparecerán aquí automáticamente en la siguiente ejecución del ETL.",
                    ],
                    className="text-muted mb-0",
                    style={"fontSize": "0.9rem"},
                ),
            ],
            className="text-center p-5",
        )

    return html.Div(
        [
            html.Div(
                [
                    html.H4("🆕 Modelos nuevos", className="mb-1", style={"fontWeight": "700"}),
                    html.P(
                        [
                            f"{_new_models_count(len(new_models))} desde {_fmt_date(tracked_since) if tracked_since else 'la línea base'} · {total_models} modelos en el catálogo de OpenRouter. ",
                            html.Small([source_link, f" · Última actualización: {fetched_at[:10]}" if fetched_at else ""], className="text-muted"),
                        ],
                        className="text-muted mb-3",
                        style={"fontSize": "0.9rem"},
                    ),
                ]
            ),
            summary_cards,
            body,
        ]
    )


# ═══════════════════════════════════════════════════════════════
# MAIN: Combined Benchmarks Tab
# ═══════════════════════════════════════════════════════════════


def render_benchmarks_tab() -> html.Div:
    """Render the full benchmarks tab with top-level source tabs."""
    # Top-level tabs: Community Leaderboard | LiveBench | New Models | BridgeBench | Model Leaderboard
    top_tabs = [
        dbc.Tab(
            label="🌐 Ranking comunitario",
            tab_id="benchmarks-community",
            children=[_render_community_leaderboard_section()],
        ),
        dbc.Tab(
            label="🧪 LiveBench",
            tab_id="benchmarks-livebench",
            children=[_render_livebench_section()],
        ),
        dbc.Tab(
            label="🆕 Modelos nuevos",
            tab_id="benchmarks-openrouter-new",
            children=[_render_openrouter_new_models_section()],
        ),
        dbc.Tab(
            label="🏆 BridgeBench.ai",
            tab_id="benchmarks-bridgebench",
            children=[_render_bridgebench_section()],
        ),
        dbc.Tab(
            label="📊 Ranking de modelos",
            tab_id="benchmarks-model-leaderboard",
            children=[_render_model_leaderboard_section()],
        ),
    ]

    return html.Div(
        [
            dbc.Tabs(
                top_tabs,
                id="benchmarks-source-tabs",
                active_tab="benchmarks-community",
                className="nav-fill mb-4",
                style={"fontSize": "1.1rem"},
            ),
        ]
    )


def register_benchmarks_callbacks(app):
    """Register the callbacks of the benchmarks tab: the view of the model leaderboard (one callback, one output)."""

    @app.callback(
        Output(LEADERBOARD_BODY_ID, "children"),
        Input(LEADERBOARD_SEARCH_ID, "value"),
        Input(LEADERBOARD_SORT_ID, "value"),
        Input(LEADERBOARD_FILTER_ID, "value"),
        prevent_initial_call=True,
    )
    def update_llm_leaderboard(search, sort_by, filter_open):
        """Draw the leaderboard's table by the search, the sort and the filter in force."""
        try:
            leaderboard = _load_leaderboard()
            if not leaderboard.get("models"):
                return _render_no_data("🤖 Ranking de LLM")
            return _build_llm_leaderboard_body(leaderboard, search=search, sort_by=sort_by, filter_open=filter_open)
        except Exception as e:
            return dbc.Alert(f"Error al actualizar el ranking: {error_text(e)}", color="danger")
