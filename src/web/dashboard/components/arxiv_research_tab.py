"""ArXiv Research Dashboard Tab - Simplified Paper Browser
Clean, fast interface for discovering ArXiv research papers
Tabbed interface per category, mirroring the News tab style.
"""

import hashlib
import re
import sys
import time
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, html

# Ensure path compatibility
sys.path.append(str(Path(__file__).parent.parent.parent))

from src.exceptions.base import error_text
from src.intelligence.ai_engines import AITrendDetector
from src.intelligence.llm_client import MockLLMClient, get_llm_client
from src.services.data_loader import (
    ARXIV_SOURCES_CONFIG,
    get_sortable_date,
    load_data_from_file,
)
from src.services.data_loader import (
    format_article_date as format_article_date_shared,
)
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.search_utils import (
    create_search_input,
)
from src.web.dashboard.trend_utils import (
    get_trending_items_map,
    match_item_trend,
    render_trend_badge,
)

# Configure logging
logger = get_logger(__name__)

# --- Data Loading ---


def get_all_arxiv_data():
    """Load fresh ArXiv data from all configured category sources."""
    # Simple TTL cache to avoid re-reading files on each tab switch
    # Cache in module state for ~60 seconds
    global _ARXIV_CACHE
    now = time.time()
    try:
        if _ARXIV_CACHE and now - _ARXIV_CACHE.get("ts", 0) < 60:
            return _ARXIV_CACHE["data"]
    except NameError:
        pass

    data = {source_key: load_data_from_file(config["path"]) for source_key, config in ARXIV_SOURCES_CONFIG.items()}
    _ARXIV_CACHE = {"ts": now, "data": data}
    return data


# --- Layout Generation ---

MAX_PAPERS_PER_TAB = 150  # Limit initial papers displayed per category

# Subtab that gets the citations column (enriched by the HF papers ETL:
# OpenAlex primary, CrossRef fallback)
CITATIONS_SOURCE_KEY = "hf_trending"

# Provenance tooltip per citation_source value ("openalex" | "doi" | "title")
_CITATION_SOURCE_TOOLTIPS = {
    "openalex": "Citas según OpenAlex · coincidencia por título",
    "doi": "Citas según CrossRef · coincidencia por DOI",
    "title": "Citas según CrossRef · coincidencia por título",
}
_CITATION_TOOLTIP_FALLBACK = "Número de citas"

# The names of the categories as the bar, the search box and the alerts say them, in Spanish: a common noun is
# translated (T-248); "HF Trending" and "alphaXiv" are the sources' own names and stay, as the glossary keeps Hacker
# News or LiveBench. ``ARXIV_SOURCES_CONFIG`` keeps its English names: the API serves them, and the tab must not change
# what another reader sees. A category added there later keeps its name.
_CATEGORY_LABELS = {
    "hf_trending": "🔥 HF Trending",
    "alphaxiv_trending": "\U0001f4ac\ufe0f alphaXiv",  # the speech bubble with its variation selector: without it the bubble renders in grey
    "all_arxiv": "Todos los artículos",
    "machine_learning": "Aprendizaje automático",
    "computer_vision": "Visión por computador",
    "nlp": "PLN",
    "neural_networks": "Redes neuronales",
    "robotics": "Robótica",
    "reinforcement_learning": "Aprendizaje por refuerzo e IA",
    "security": "Seguridad y privacidad",
    "systems_cloud": "Sistemas y nube",
    "quantum": "Computación cuántica",
    "data_engineering": "Ingeniería de datos",
}


def _category_label(source_key: str) -> str:
    """The name of a category as the bar shows it; the name in the source config for a category not named above."""
    return _CATEGORY_LABELS.get(source_key) or ARXIV_SOURCES_CONFIG[source_key]["name"]


def _category_name(source_key: str) -> str:
    """The name of a category as a sentence says it (the search box, the alerts): the label without its emoji."""
    return re.sub(r"^\W+", "", _category_label(source_key))


def format_article_date(paper):
    """Wrapper for shared formatting."""
    return format_article_date_shared(paper)


def citation_count_display(paper):
    """Return the paper's citation count as a non-negative int, or None when absent/invalid."""
    count = paper.get("citation_count")
    if isinstance(count, bool) or not isinstance(count, (int, float)) or count < 0:
        return None
    return int(count)


def citation_tooltip_label(source):
    """Return the provenance line for the citation badge tooltip (source-aware)."""
    return _CITATION_SOURCE_TOOLTIPS.get(source, _CITATION_TOOLTIP_FALLBACK)


def render_citation_cell(paper):
    """Render the 📝 Citas table cell for a paper (em dash when no data)."""
    count = citation_count_display(paper)
    if count is None:
        return html.Td("—", className="small text-muted")
    source = str(paper.get("citation_source") or "").strip()
    tooltip_parts = [citation_tooltip_label(source)]
    doi = str(paper.get("citation_doi") or "").strip()
    badge = dbc.Badge(
        f"📝 {count:,}",
        color="secondary",
        pill=True,
        className="fw-normal",
        style={"fontSize": "0.75rem"},
    )
    if doi:
        tooltip_parts.append(f"doi.org/{doi}")
        return html.Td(
            html.A(
                badge,
                href=f"https://doi.org/{doi}",
                target="_blank",
                title=" · ".join(tooltip_parts),
                className="text-decoration-none",
            )
        )
    return html.Td(badge, title=" · ".join(tooltip_parts))


def arxiv_table_header(show_citations):
    """Build the table header row, with the optional 📝 Citas column appended."""
    columns = [html.Th(""), html.Th("Título"), html.Th("Autores"), html.Th("Fecha de publicación")]
    if show_citations:
        columns.append(html.Th("📝 Citas"))
    return [html.Thead(html.Tr(columns))]


# Expandable-row pattern ids (spec 10 M2): the ▸ button and the collapsed
# detail share the per-paper hash as their pattern index.
ARXIV_EXPAND_BTN_TYPE = "arxiv-expand-btn"
ARXIV_DETAIL_COLLAPSE_TYPE = "arxiv-detail-collapse"

# The tab: one category bar, one search box and one container for the table of
# the category that is open. Only that category is in the page: every paper is
# two pattern-matching ids (button and detail), and with all the categories
# rendered at once the page held more than two thousand of them and froze the
# browser (T-172).
ARXIV_TABS_ID = "arxiv-category-tabs-main"
ARXIV_TAB_ID_PREFIX = "arxiv-tab-"
ARXIV_SEARCH_ID = "arxiv-search"
ARXIV_CONTENT_ID = "arxiv-category-results"
ARXIV_SEARCH_DEBOUNCE_MS = 400  # the table of a category weighs several hundred KiB: wait for a pause

# AI trend analysis (T-487): the in-memory detector of ``src/intelligence/ai_engines.py``, plugged in.
# One click scores the newest papers of the open category; every paper costs an LLM call, so the
# analysis stays behind the button, and without a key in ``.env`` the button says so, quietly.
ARXIV_AI_BUTTON_ID = "arxiv-ai-analysis-btn"
ARXIV_AI_OUTPUT_ID = "arxiv-ai-analysis-output"
ARXIV_AI_ANALYSIS_LIMIT = 8
ARXIV_AI_HINT = f"Puntúa los {ARXIV_AI_ANALYSIS_LIMIT} artículos más recientes de la categoría abierta con el detector de tendencias."
ARXIV_AI_NO_KEY_LINE = "El análisis IA necesita una clave de LLM: pon WATCHTOWER_LLM__PROVIDER=openai y WATCHTOWER_LLM__OPENAI_API_KEY=<tu clave> en el archivo .env, y vuelve a pulsar."


def _paper_hash(paper: dict) -> str:
    """Stable per-paper key for the expand/collapse pattern-matching ids."""
    key = paper.get("link") or paper.get("id") or paper.get("title", "")
    return hashlib.md5(str(key).encode("utf-8")).hexdigest()


def _render_paper_detail(paper: dict) -> dbc.Card:
    """Detail card revealed by the ▸ expander: full abstract + cluster (spec 10 M2).

    Degrades gracefully when the enrichment fields are missing: papers without
    an abstract or cluster render an explicit placeholder instead of nothing.
    """
    summary = str(paper.get("summary") or "").strip()
    cluster_label = str(paper.get("cluster_label") or "").strip()
    keywords = paper.get("cluster_keywords") or paper.get("extracted_keywords")
    if isinstance(keywords, str):
        keyword_items = [k.strip() for k in keywords.split(",") if k.strip()]
    elif isinstance(keywords, (list, tuple)):
        keyword_items = [str(k) for k in keywords if k]
    else:
        keyword_items = []

    body: list[Any] = []
    if summary:
        body.append(
            html.Div(
                [
                    html.Span("Resumen", className="text-uppercase small text-muted me-2"),
                    html.P(summary, className="mb-2", style={"whiteSpace": "pre-line", "fontSize": "0.85rem"}),
                ]
            )
        )
    if cluster_label or keyword_items:
        cluster_bits = []
        if cluster_label:
            cluster_bits.append(dbc.Badge(f"🧩 {cluster_label}", color="info", pill=True, className="me-1"))
        cluster_bits.extend(dbc.Badge(k, color="secondary", pill=True, className="me-1 fw-normal") for k in keyword_items[:8])
        body.append(html.Div(cluster_bits, className="mb-1"))

    if not body:
        body.append(html.P("Sin resumen ni clúster para este artículo.", className="text-muted small mb-0"))

    return dbc.Card(dbc.CardBody(body), color="dark", outline=True, className="m-2")


def _build_paper_rows(papers: list, show_citations: bool, trending_map: dict) -> list:
    """Build the table body rows for a list of papers (spec 10 M2).

    Every paper renders as TWO ``html.Tr``: the regular row (title/authors/
    date[/citations]) preceded by a ▸ expander cell, plus a hidden detail row
    holding the collapsed abstract+cluster card. Shared by the eager layout
    render and the search callback so both stay in sync.

    Args:
        papers: Paper dicts as produced by the ArXiv/HF ETLs.
        show_citations: Append the 📝 Citas column (HF Trending feed only).
        trending_map: Pre-loaded trend records for badge matching.

    Returns:
        Flat list of ``html.Tr`` components for the table body.
    """
    detail_colspan = 4 + (1 if show_citations else 0)
    rows: list = []
    for paper in papers:
        trend_record = match_item_trend(paper, trending_map)
        trend_badge = render_trend_badge(trend_record)

        title = str(paper.get("title") or "").replace("\n", " ").strip() or "Sin título"  # a paper without one says so, not an empty cell
        url = paper.get("link") or paper.get("id")
        github_url = paper.get("github_html_url")

        authors_list = paper.get("authors", [])
        authors_display = ", ".join(authors_list[:3]) + (f" +{len(authors_list) - 3} más" if len(authors_list) > 3 else "") if isinstance(authors_list, list) else str(authors_list)

        date_display = format_article_date(paper)
        row_class = "trending-item" if trend_record is not None else ""

        title_elements: list[Any] = [
            html.A(title, href=url, target="_blank", className="text-decoration-none fw-bold") if url else title,
        ]

        if github_url:
            title_elements.append(
                html.A(
                    icon("github", "ms-2 text-dark"),
                    href=github_url,
                    target="_blank",
                    title="Ver el repositorio en GitHub",
                    className="text-decoration-none",
                )
            )

        if trend_badge:
            title_elements.append(html.Span(trend_badge, className="ms-2"))

        expand_btn = html.Button(
            "▸",
            id={"type": ARXIV_EXPAND_BTN_TYPE, "index": _paper_hash(paper)},
            n_clicks=0,
            type="button",
            className="btn btn-sm btn-outline-secondary py-0 px-2",
            title="Mostrar resumen y clúster",
            style={"fontSize": "0.7rem", "lineHeight": 1.4},
        )

        row_cells = [
            html.Td(expand_btn, className="align-middle", style={"width": "2.2rem"}),
            html.Td(title_elements),
            html.Td(authors_display, className="small text-muted"),
            html.Td(date_display, className="small text-muted"),
        ]
        if show_citations:
            row_cells.append(render_citation_cell(paper))

        rows.append(html.Tr(row_cells, className=row_class))
        rows.append(
            html.Tr(
                html.Td(
                    dbc.Collapse(
                        _render_paper_detail(paper),
                        id={"type": ARXIV_DETAIL_COLLAPSE_TYPE, "index": _paper_hash(paper)},
                        is_open=False,
                    ),
                    colSpan=detail_colspan,
                    className="p-0",
                ),
                className="arxiv-detail-row",
            )
        )
    return rows


def _match_papers(papers: list[dict], search_term: str) -> list[dict]:
    """The papers matching ``search_term``, case-insensitively, in title, abstract or authors; all of them when it is empty."""
    if not search_term:
        return papers
    needle = search_term.lower()
    return [p for p in papers if needle in str(p.get("title", "")).lower() or needle in str(p.get("summary", "")).lower() or needle in str(p.get("authors", "")).lower()]


def create_arxiv_category_tab_content(source_key: str, search_term: str = "") -> html.Div:
    """Build the content of one ArXiv category as a table.

    Args:
        source_key: Key in ``ARXIV_SOURCES_CONFIG``.
        search_term: When given, only matching papers are listed, newest first, and an alert says how
            many matched; empty lists the newest papers.

    Returns:
        An info alert when the category has no papers (or none matches), otherwise the count alert
        (only while searching) and the table in its scroll container.
    """
    category = _category_name(source_key)
    # A copy: the cached list stays as the loader left it
    papers = sorted(get_all_arxiv_data().get(source_key, []), key=get_sortable_date, reverse=True)
    if not papers:
        return dbc.Alert(f"{category}: sin artículos todavía.", color="info", className="mt-3")
    matches = _match_papers(papers, search_term)
    if not matches:
        return dbc.Alert(f"Sin resultados para '{search_term}' en {category}.", color="info", className="mt-3")

    # Citations column only exists for the CrossRef-enriched HF Trending feed
    show_citations = source_key == CITATIONS_SOURCE_KEY

    # Table body: one visible row + one expandable detail row per paper (spec 10 M2)
    table_body_rows = _build_paper_rows(matches[:MAX_PAPERS_PER_TAB], show_citations, get_trending_items_map())

    table = dbc.Table(
        arxiv_table_header(show_citations) + [html.Tbody(table_body_rows)],
        bordered=True,
        hover=True,
        responsive=True,
        striped=True,
        size="sm",
        color="dark",
        className="table-responsive mb-0",
    )

    children: list[Any] = []
    if search_term:
        # A search never lists more than the default view: every paper is two pattern-matching ids
        found = f"1 artículo coincide con '{search_term}'" if len(matches) == 1 else f"{len(matches)} artículos coinciden con '{search_term}'"
        children.append(dbc.Alert(f"📰 {found}" + (f" · se muestran los primeros {MAX_PAPERS_PER_TAB}" if len(matches) > MAX_PAPERS_PER_TAB else ""), color="success", className="mb-3 mt-3"))
    children.append(table)

    return html.Div(
        children,
        style={
            "maxHeight": "800px",
            "overflowY": "auto",
            "paddingRight": "15px",
        },
    )


def _arxiv_source_key(active_tab) -> str:
    """The category behind a tab id of the bar; the first category when the id is not one of them."""
    tab_id = str(active_tab or "")
    key = tab_id[len(ARXIV_TAB_ID_PREFIX) :] if tab_id.startswith(ARXIV_TAB_ID_PREFIX) else ""
    keys = _arxiv_source_keys()
    return key if key in keys else keys[0]


def _arxiv_placeholder(source_key: str) -> str:
    """What the search box says for a category."""
    return f"Filtrar {_category_name(source_key)} por título, autor o resumen…"


def _arxiv_category_update(triggered_id, active_tab, search_term) -> tuple[Any, Any, Any]:
    """What the controller answers: the table of the category that is open, and the search box as it must be left.

    Switching category shows the new one unfiltered, empties the search box (only when it held
    something, so the box does not trigger the controller a second time) and renames its
    placeholder; typing leaves the box as it is.
    """
    source_key = _arxiv_source_key(active_tab)
    switched = triggered_id == ARXIV_TABS_ID
    try:
        content = create_arxiv_category_tab_content(source_key, "" if switched else (search_term or "").strip())
    except Exception as e:
        logger.error(f"Error showing the ArXiv category {source_key}: {error_text(e)}")
        content = dbc.Alert(f"Error al filtrar los artículos: {error_text(e)}", color="danger")
    if switched:
        return content, "" if search_term else dash.no_update, _arxiv_placeholder(source_key)
    return content, dash.no_update, dash.no_update


def _score_text(score: float) -> str:
    """A score with a comma decimal, the way the tab says its numbers («0,81»)."""
    return f"{score:.2f}".replace(".", ",")


def _arxiv_ai_analysis_card(source_key: str, results: list[dict[str, Any]]) -> dbc.Card:
    """The card of one click on the analysis button: the scored papers, best first.

    What the LLM declined to analyze keeps its heuristic score and says so; a
    result without innovations, summary or reasoning renders its score alone.
    """
    rows: list[Any] = []
    for result in results:
        title: Any = html.A(result["title"], href=result.get("url"), target="_blank", className="text-decoration-none fw-bold") if result.get("url") else result["title"]
        head: list[Any] = [title, html.Span(_score_text(result["score"]), className="ms-2 fw-bold")]
        if result.get("complexity"):
            head.append(dbc.Badge(f"Complejidad: {result['complexity']}", color="info", pill=True, className="ms-2"))
        row: list[Any] = [html.Div(head, className="mb-1")]
        if result.get("key_innovations"):
            row.append(html.Div([dbc.Badge(f"✦ {innovation}", color="secondary", pill=True, className="me-1 fw-normal") for innovation in result["key_innovations"]], className="mb-1"))
        if result.get("summary"):
            row.append(html.P(result["summary"], className="mb-1", style={"fontSize": "0.85rem"}))
        if result.get("reasoning"):
            row.append(html.P(result["reasoning"], className="text-muted small mb-1"))
        if not result.get("llm_analyzed"):
            row.append(html.P("Puntuación heurística: el LLM no analizó este artículo.", className="text-muted small fst-italic mb-1"))
        rows.append(html.Div(row, className="pb-2 mb-2 border-bottom"))
    return dbc.Card(
        [
            dbc.CardHeader(f"🧠 Análisis IA de tendencias · {_category_name(source_key)}"),
            dbc.CardBody(rows or [html.P("Sin análisis disponible.", className="text-muted small mb-0")]),
        ],
        color="dark",
        outline=True,
        className="mt-2",
    )


def _arxiv_ai_analysis_update(n_clicks, active_tab) -> Any:
    """What the analysis button answers: the card of scored papers, or the quiet line that asks for the key.

    Without an LLM key the client's factory answers its mock: the button then says what the ``.env``
    needs, quietly — never an error card. Anything the detector raises comes out as the tab's error
    line, through ``error_text``, which leads with the type and repeats no address (T-410).
    """
    if not n_clicks:
        return dash.no_update
    source_key = _arxiv_source_key(active_tab)
    papers = sorted(get_all_arxiv_data().get(source_key, []), key=get_sortable_date, reverse=True)[:ARXIV_AI_ANALYSIS_LIMIT]
    if not papers:
        return dbc.Alert(f"Sin artículos que analizar en {_category_name(source_key)}.", color="info", className="mt-2")
    if isinstance(get_llm_client(), MockLLMClient):
        return html.P(ARXIV_AI_NO_KEY_LINE, className="text-muted small mt-2 mb-0")
    try:
        results = AITrendDetector().analyze_papers(papers, limit=ARXIV_AI_ANALYSIS_LIMIT)
    except Exception as e:
        logger.error(f"AI trend analysis failed for {source_key}: {error_text(e)}")
        return dbc.Alert(f"Error en el análisis IA: {error_text(e)}", color="danger", className="mt-2")
    return _arxiv_ai_analysis_card(source_key, results)


def register_arxiv_callbacks(app):
    """Register the category controller, its clear button and the row expander."""

    @app.callback(
        Output(ARXIV_CONTENT_ID, "children"),
        Output(ARXIV_SEARCH_ID, "value"),
        Output(ARXIV_SEARCH_ID, "placeholder"),
        Input(ARXIV_TABS_ID, "active_tab"),
        Input(ARXIV_SEARCH_ID, "value"),
        # Idle on insertion: the layout already carries the table of the category that is open.
        prevent_initial_call=True,
    )
    def update_arxiv_category(active_tab, search_term):
        """Show the open category, filtered by the search box."""
        return _arxiv_category_update(dash.ctx.triggered_id, active_tab, search_term)

    # Clear search callback
    @app.callback(
        Output(ARXIV_SEARCH_ID, "value", allow_duplicate=True),
        Input(f"{ARXIV_SEARCH_ID}-clear", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_arxiv_search(n_clicks):
        """Clear search input."""
        if n_clicks:
            return ""
        return dash.no_update

    # Expandable rows (spec 10 M2): one pattern-matching callback serves every
    # paper's ▸ expander — buttons and collapses share the per-paper hash as
    # their pattern index, so each pair toggles independently.
    @app.callback(
        Output({"type": ARXIV_DETAIL_COLLAPSE_TYPE, "index": dash.MATCH}, "is_open"),
        Input({"type": ARXIV_EXPAND_BTN_TYPE, "index": dash.MATCH}, "n_clicks"),
        prevent_initial_call=True,
    )
    def toggle_arxiv_paper_detail(n_clicks):
        """Toggle the paper's collapsed detail row (odd clicks open); an expander as it arrives has no click yet."""
        if not n_clicks:
            return dash.no_update
        return bool(n_clicks % 2)

    # AI trend analysis (T-487): the detector of ``src/intelligence`` scores the open category on demand.
    @app.callback(
        Output(ARXIV_AI_OUTPUT_ID, "children"),
        Input(ARXIV_AI_BUTTON_ID, "n_clicks"),
        State(ARXIV_TABS_ID, "active_tab"),
        prevent_initial_call=True,
    )
    def run_arxiv_ai_analysis(n_clicks, active_tab):
        """Score the open category's newest papers with the AI trend detector."""
        return _arxiv_ai_analysis_update(n_clicks, active_tab)


def _arxiv_source_keys() -> list[str]:
    """The categories, in the order of the bar: the one of ``ARXIV_SOURCES_CONFIG`` (the trending feeds first, then All)."""
    return list(ARXIV_SOURCES_CONFIG)


# Main function to render the ArXiv tab
def render_arxiv_research_tab():
    """Render the ArXiv tab: the category bar, the search box and the table of the category that is open."""
    keys = _arxiv_source_keys()
    if not keys:
        return html.Div(
            [
                html.H3([icon("graduation-cap", "me-2 text-primary"), "ArXiv Research"], className="mb-3"),
                dbc.Alert("No hay categorías de ArXiv configuradas.", color="info"),
            ]
        )
    first = keys[0]
    # "ArXiv Research" is the main tab's name, the one the user chose (T-248); the categories are the tab's words
    return html.Div(
        [
            html.H3([icon("graduation-cap", "me-2 text-primary"), "ArXiv Research"], className="mb-3"),
            dbc.Tabs(
                [dbc.Tab(label=_category_label(key), tab_id=f"{ARXIV_TAB_ID_PREFIX}{key}") for key in keys],
                id=ARXIV_TABS_ID,
                # Given, the bar does not set it on mount: that update would run the controller on insertion
                active_tab=f"{ARXIV_TAB_ID_PREFIX}{first}",
            ),
            html.Div(
                create_search_input(
                    input_id=ARXIV_SEARCH_ID,
                    placeholder=_arxiv_placeholder(first),
                    clear_button=True,
                    debounce=ARXIV_SEARCH_DEBOUNCE_MS,
                ),
                className="mt-3",
            ),
            # The AI trend analysis stays behind its button: every paper it scores costs an LLM call
            html.Div(
                [
                    dbc.Button("🧠 Análisis IA de tendencias", id=ARXIV_AI_BUTTON_ID, color="outline-info", size="sm"),
                    html.Small(ARXIV_AI_HINT, className="text-muted ms-2"),
                ],
                className="mt-2 d-flex align-items-center flex-wrap",
            ),
            # One LLM call per paper: the spinner says the answer is on its way
            dbc.Spinner(html.Div(id=ARXIV_AI_OUTPUT_ID), size="sm", color="secondary"),
            # The open category's table is rendered here, so opening the tab costs no extra request
            html.Div(id=ARXIV_CONTENT_ID, children=create_arxiv_category_tab_content(first)),
        ]
    )
