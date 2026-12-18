"""Skills & MCPs tab: the rankings of agent skills and MCP servers (T-141).

Six public rankings, read without a key, one subtab each: skills.sh (Trending 24 h, Hot and All time), Linkly
"Best Skills" (Best 100 skills and Top skill repositories), the Smithery registry, the mcp.so Top 100, the GitHub
MCP Registry and the artifacta Top 100. Each ranking is a file under ``data/skills_mcp/`` that its ETL
(``src/etl/skills_mcp/``) rewrites on every cycle as long as the source answers, and keeps when it does not.

Like Feeds and the Knowledge Garden, the layout is a shell per subtab and each table is built when the subtab is
opened (T-136, T-170): a dispatcher on the subtab bar marks the subtab opened and only its controller builds a
page. Only the open subtab keeps its table (T-250), as in the garden (T-168): a clientside prune drops the page of a
subtab when it is left, since every Dash answer costs the renderer a pass over what is mounted, and opening it again
builds it where it was left. skills.sh and Linkly publish a ranking per period: their subtabs switch between them
with buttons, the way Trendshift does in the garden (T-224). Every subtab has a search box, a pager, a list/cards
toggle and the garden's star (``kg_state.js``, through the helpers of ``knowledge_garden_tab``).

The files are read here and not through ``load_data_from_file``: that loader keeps one record per address, and a
registry lists servers, not addresses (on 2026-12-01 five Smithery servers shared one homepage, two servers of
the GitHub registry lived in one repository, and half of Linkly's skills gave no address at all).
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from src.exceptions.base import error_text
from src.services.data_loader import SKILLS_MCP_SOURCES_CONFIG
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.logging import get_logger
from src.web.dashboard.components import knowledge_garden_tab as garden
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.shared.cache import TTLDataCache, read_text
from src.web.dashboard.components.shared.loading import loading_zone
from src.web.dashboard.components.shared.table import render_items_table, title_cell
from src.web.dashboard.search_utils import create_search_input, filter_content, highlight_segments
from src.web.dashboard.utils import clicked_prop

logger = get_logger(__name__)

# --- Subtabs ---

# Single source of truth for the subtabs; every id of the tab is derived from the source key. ``rankings`` maps
# the name of a ranking of that source to its file (its key in ``SKILLS_MCP_SOURCES_CONFIG``); a source with
# several gets a button per ranking, labelled by ``titles``.
SKILLS_MCP_SOURCES: list[dict[str, Any]] = [
    {
        "source": "skills_sh",
        "label": "skills.sh",
        "rankings": {"trending": "skills_sh_trending", "hot": "skills_sh_hot", "all_time": "skills_sh_all_time"},
        "titles": {"trending": "Tendencia 24 h", "hot": "Calientes", "all_time": "Histórico"},
    },
    {"source": "linkly", "label": "Linkly", "rankings": {"best_100": "linkly_best_skills", "top_repos": "linkly_top_repos"}, "titles": {"best_100": "Mejores skills", "top_repos": "Repos de skills"}},
    {"source": "smithery", "label": "Smithery", "rankings": {"top": "smithery_servers"}, "titles": {"top": "Top 100"}},
    {"source": "mcpso", "label": "mcp.so", "rankings": {"top": "mcpso_top_servers"}, "titles": {"top": "Top 100"}},
    {"source": "github_mcp", "label": "GitHub MCP", "rankings": {"top": "github_mcp_registry"}, "titles": {"top": "Registro"}},
    {"source": "artifacta", "label": "Artifacta", "rankings": {"top": "artifacta_top_servers"}, "titles": {"top": "Top 100"}},
]

MAX_ITEMS_PER_TAB = 50  # rows per page: the rest is reached with Anterior / Siguiente
SEARCHABLE_FIELDS = ["title", "description", "author", "platform", "repository", "skill", "skill_id", "qualified_name", "registry_name", "language", "topics", "category", "npm_package", "vendor"]
SEARCH_DEBOUNCE_MS = 400  # the search runs on the server: wait for a pause in typing
TABS_ID = "skills-mcp-source-tabs"
RESULTS_STYLE = {"maxHeight": "860px", "overflowY": "auto", "paddingRight": "15px"}
EMPTY = "—"
DESCRIPTION_MAX_CHARS = 180

# List and cards (the toggle of the garden, spec 03 F2). The button shows what a click switches to.
VIEWS = ("list", "cards")
VIEW_TOGGLE_LABELS = {"list": "▦ Tarjetas", "cards": "☰ Lista"}

# A ranking read more than this ago says so above its rows: the age the freshness watcher warns at.
STALE_AFTER = timedelta(hours=26)

# Star clicks. The stars are the garden's (see knowledge_garden_tab.KG_SAVE_REQUEST_ID); this tab's layout is
# never in the page with the garden's, so it carries a request store of its own.
SAVE_REQUEST_ID = "skills-mcp-save-request"
SAVE_OUTCOME_ID = "skills-mcp-save-outcome"
SAVED_TAB = "skills_mcp"

_RANKING_BUTTON = "-ranking-"
_RANKING_STORE = "-ranking"

# What each ranking counts (the header of its column), the date it dates its rows by and what goes next to it.
HEADERS: dict[str, dict[str, str]] = {
    "skills_sh_trending": {"metric": "Instalaciones 24 h", "date_header": "Visto por primera vez", "date_field": "first_seen", "extras_header": "Repositorio"},
    "skills_sh_hot": {"metric": "Instalaciones 1 h", "date_header": "Visto por primera vez", "date_field": "first_seen", "extras_header": "Repositorio"},
    "skills_sh_all_time": {"metric": "Instalaciones", "date_header": "Visto por primera vez", "date_field": "first_seen", "extras_header": "Repositorio"},
    "linkly_best_skills": {"metric": "Puntuación", "date_header": "Visto por primera vez", "date_field": "first_seen", "extras_header": "Plataforma"},
    "linkly_top_repos": {"metric": "Estrellas", "date_header": "Último push", "date_field": "pushed_at", "extras_header": "Temas"},
    "smithery_servers": {"metric": "Usos", "date_header": "Registrado", "date_field": "registered_at", "extras_header": "Etiquetas"},
    "mcpso_top_servers": {"metric": "Búsquedas/mes", "date_header": "Visto por primera vez", "date_field": "first_seen", "extras_header": "Puntuación"},
    "github_mcp_registry": {"metric": "Estrellas", "date_header": "Último push", "date_field": "pushed_at", "extras_header": "Lenguaje"},
    "artifacta_top_servers": {"metric": "Puntuación", "date_header": "Último push", "date_field": "pushed_at", "extras_header": "Paquete"},
}

# One line under the title of each subtab: what the ranking ranks by.
NOTES: dict[str, str] = {
    "skills_sh_trending": "Instalaciones de las últimas 24 horas.",
    "skills_sh_hot": "Instalaciones de la última hora frente a la misma hora de ayer.",
    "skills_sh_all_time": "Instalaciones desde el origen.",
    "linkly_best_skills": "Puntuación de Linkly AI entre los skills de skills.sh, ClawHub y skillhub.cn.",
    "linkly_top_repos": "Repositorios de skills por estrellas.",
    "smithery_servers": "Servidores del registro por número de usos.",
    "mcpso_top_servers": "Top 100 por búsquedas (50 %), estrellas (35 %) y calidad (15 %).",
    "github_mcp_registry": "Servidores del registro de GitHub por estrellas.",
    "artifacta_top_servers": "Top 100 por estrellas, descargas de npm y actividad.",
}

# The rankings whose source gives no description (skills.sh): a column of dashes says nothing, so there is none.
WITHOUT_DESCRIPTION = frozenset({"skills_sh_trending", "skills_sh_hot", "skills_sh_all_time"})

_BADGE_COLORS = {"Oficial": "warning", "Verificado": "success", "Smithery": "info", "npm": "info"}

# Markdown images and links, and HTML tags, in a description: shown as the text they carry (Smithery writes links).
_MARKDOWN_OR_TAG = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[([^\]]+)\]\([^)]*\)|</?[A-Za-z][^>]*>", re.DOTALL)


def _source(source: str) -> dict[str, Any]:
    return next(entry for entry in SKILLS_MCP_SOURCES if entry["source"] == source)


def _search_id(source: str) -> str:
    return f"skills-mcp-search-{source}"


def _tab_id(source: str) -> str:
    return f"skills-mcp-tab-{source}"


# --- Data loading ---


def _read_ranking(path: str | Path) -> list[dict[str, Any]]:
    """The records of one ranking file, in the file's order, every one of them; nothing when there is no usable file.

    Not ``load_data_from_file``: it keeps one record per address, and these rankings list servers, not addresses.
    """
    try:
        raw = json.loads(read_text(path))
    except (OSError, ValueError):
        return []
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _load_rankings() -> dict[str, list[dict[str, Any]]]:
    """Every ranking's records, in the order of their file: the ranking's own order."""
    return {key: _read_ranking(config["path"]) for key, config in SKILLS_MCP_SOURCES_CONFIG.items()}


_cache = TTLDataCache(ttl_seconds=60)


def get_rankings(force_refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
    """The records of every ranking, keyed by file (60 s cache)."""
    return _cache.get(_load_rankings, force_refresh=force_refresh)


# --- Formatting ---


def _is_count(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _format_int(value: Any) -> str:
    """``1787832`` as ``1.787.832``; ``—`` when the source gives no count."""
    return f"{value:,}".replace(",", ".") if _is_count(value) else EMPTY


def _decimal(number: float) -> str:
    """One decimal with the Spanish comma, and none when it is a zero."""
    text = f"{number:.1f}".replace(".", ",")
    return text[:-2] if text.endswith(",0") else text


def _format_score(value: Any) -> str:
    """A score with one decimal: ``77,3``; ``—`` without one."""
    return f"{float(value):.1f}".replace(".", ",") if _is_count(value) else EMPTY


def _format_compact(value: Any) -> str:
    """``34800`` as ``34,8 K`` and ``2941333`` as ``2,9 M``, for the figures next to the main one."""
    if not _is_count(value):
        return EMPTY
    if value >= 1_000_000:
        return f"{_decimal(value / 1_000_000)} M"
    if value >= 10_000:
        return f"{_decimal(value / 1_000)} K"
    return _format_int(value)


def _parse_iso(value: Any) -> datetime | None:
    """An ISO 8601 stamp of a record (``2026-11-29T03:06:01Z``) as an aware datetime in UTC; ``None`` without one.

    ``read_stamp()`` answers the instant whichever way it is said (T-409, T-428): a stamp with another offset comes on the clock of UTC too.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        return in_utc(read_stamp(value))
    except ValueError:
        return None


def _format_date(value: Any) -> str:
    """The day of a stamp, in UTC like every date of the dashboard: ``2026-11-29``; ``—`` without one."""
    parsed = _parse_iso(value)
    return parsed.astimezone(UTC).strftime("%Y-%m-%d") if parsed else EMPTY


def _format_stamp(stamp: datetime | None) -> str:
    """A datetime as ``2026-12-01 03:50 UTC``, one without its zone being UTC; ``—`` without one."""
    return in_utc(stamp).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if stamp else EMPTY


def _signed(value: Any, words: str) -> str:
    """A difference with its sign and what it measures: ``+829 en 24 h``; nothing without a figure."""
    return (f"+{value} {words}" if value >= 0 else f"{value} {words}") if _is_count(value) else ""


def _with(value: Any, words: str) -> str:
    """A count with what it counts: ``34800 estrellas`` → ``34,8 K estrellas``; nothing without a figure."""
    return f"{_format_compact(value)} {words}" if _is_count(value) else ""


# --- What a row shows ---


def _plain_text(text: str) -> str:
    """A description without its Markdown images and links and its HTML tags, on one line."""
    plain = _MARKDOWN_OR_TAG.sub(lambda match: match.group(1) or "", text)
    return " ".join(plain.split())


def _metric(key: str, item: dict[str, Any]) -> tuple[str, str]:
    """The figure a ranking ranks by and, under it, the next one it gives: ``("1965", "+789 vs ayer")``."""
    match key:
        case "skills_sh_trending" | "skills_sh_all_time":
            return _format_int(item.get("installs")), ""
        case "skills_sh_hot":
            return _format_int(item.get("installs")), _signed(item.get("change"), "vs ayer")
        case "linkly_best_skills":
            return _format_score(item.get("score")), _linkly_count(item)
        case "linkly_top_repos":
            return _format_int(item.get("stars")), _signed(item.get("stars_1d"), "en 24 h")
        case "smithery_servers":
            return _format_int(item.get("use_count")), ""
        case "mcpso_top_servers":
            return _format_int(item.get("searches_per_month")), _with(item.get("stars"), "estrellas")
        case "github_mcp_registry":
            return _format_int(item.get("stars")), ""
        case "artifacta_top_servers":
            return _format_score(item.get("score")), " · ".join(part for part in (_with(item.get("stars"), "estrellas"), _with(item.get("weekly_downloads"), "descargas npm/semana")) if part)
        case _:
            return EMPTY, ""


def _counted(value: Any, words: str) -> str:
    """A count with what it counts, to the unit: ``1787832 instalaciones``; nothing without a figure."""
    return f"{_format_int(value)} {words}" if _is_count(value) else ""


def _linkly_count(item: dict[str, Any]) -> str:
    """The count of a Linkly skill on its own platform, exact: the list mixes three, and each counts something else."""
    platform = str(item.get("platform") or "")
    if platform == "skills.sh":
        return _counted(item.get("installs"), "instalaciones")
    if platform == "ClawHub":
        return _counted(item.get("downloads_clawhub"), "descargas ClawHub")
    if platform == "skillhub.cn":
        return _counted(item.get("downloads_skillhub"), "descargas skillhub.cn")
    return ""


def _extras_parts(key: str, item: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What goes in the last column: the badges and the muted texts, in that order."""
    badges: list[str] = []
    texts: list[str] = []
    match key:
        case "skills_sh_trending" | "skills_sh_hot" | "skills_sh_all_time":
            if item.get("is_official") is True:
                badges.append("Oficial")
            if item.get("repository"):
                texts.append(str(item["repository"]))
        case "linkly_best_skills":
            if item.get("platform"):
                badges.append(str(item["platform"]))
            if item.get("category"):
                texts.append(str(item["category"]))
        case "linkly_top_repos":
            badges += [topic for topic in (str(topic).strip() for topic in item.get("topics") or [] if topic) if topic][:3]
            if _is_count(item.get("skills_tracked")):
                texts.append(f"{_format_int(item['skills_tracked'])} skills")
        case "smithery_servers":
            if item.get("verified") is True:
                badges.append("Verificado")
            if item.get("by_smithery") is True:
                badges.append("Smithery")
        case "mcpso_top_servers":
            if _is_count(item.get("score")):
                badges.append(_format_int(item["score"]))
        case "github_mcp_registry":
            if item.get("language"):
                badges.append(str(item["language"]))
            if item.get("license"):
                texts.append(str(item["license"]))
            if item.get("version"):
                texts.append(f"v{item['version']}")
        case "artifacta_top_servers":
            if item.get("npm_package"):
                badges.append("npm")
                texts.append(str(item["npm_package"]))
    return badges, texts


def _badge(text: str, title: str | None = None) -> dbc.Badge:
    return dbc.Badge(text, color=_BADGE_COLORS.get(text, "secondary"), pill=True, className="fw-normal", title=title)


def _extras(key: str, item: dict[str, Any]) -> html.Div:
    """The last column of a row: a badge per label the source marks, then its muted texts."""
    badges, texts = _extras_parts(key, item)
    score_title = "Puntuación de mcp.so: búsquedas 50 %, estrellas 35 %, calidad 15 %" if key == "mcpso_top_servers" else None
    children: list[Any] = [_badge(text, score_title) for text in badges]
    if texts:
        children.append(html.Span(" · ".join(texts), className="small text-muted"))
    return html.Div(children or EMPTY, className="d-flex flex-wrap gap-1 align-items-center")


def _subtitle(key: str, item: dict[str, Any]) -> str:
    """The line under a name where the registry's own name tells two entries apart; nothing elsewhere."""
    field = {"smithery_servers": "qualified_name", "github_mcp_registry": "registry_name", "artifacta_top_servers": "registry_name"}.get(key)
    return str(item.get(field) or "") if field else ""


def _star(item: dict[str, Any]) -> html.Button:
    return garden._save_button(item, SAVE_REQUEST_ID, SAVED_TAB)


def _name_cell(key: str, item: dict[str, Any], search_term: str) -> html.Div:
    return title_cell(item, search_term, url_fields=("url",), subtitle=_subtitle(key, item) or None)


def _text(value: Any, search_term: str) -> Any:
    if not value:
        return EMPTY
    text = str(value)
    return html.Div(highlight_segments(text, search_term) if search_term else text)


def _description(item: dict[str, Any], search_term: str = "") -> Any:
    """The description as plain text, cut after ``DESCRIPTION_MAX_CHARS``; ``—`` without one."""
    text = _plain_text(str(item.get("description") or ""))
    if not text:
        return EMPTY
    clipped = text[:DESCRIPTION_MAX_CHARS] + ("…" if len(text) > DESCRIPTION_MAX_CHARS else "")
    return html.Div(highlight_segments(clipped, search_term) if search_term else clipped, className="small", style={"overflowWrap": "anywhere"})


def _metric_cell(key: str, item: dict[str, Any]) -> html.Div:
    value, note = _metric(key, item)
    return html.Div([html.Div(value), html.Div(note, className="small text-muted") if note else None], className="text-end")


def _columns(key: str, search_term: str) -> list[dict[str, Any]]:
    headers = HEADERS[key]
    columns: list[dict[str, Any]] = [
        {"header": "", "cell": _star, "td_kwargs": {"style": {"width": "2rem"}}},
        {"header": "Nombre", "cell": lambda item: _name_cell(key, item, search_term)},
        {"header": "Autor", "cell": lambda item: _text(item.get("author"), search_term), "td_kwargs": {"className": "text-nowrap"}},
    ]
    if key not in WITHOUT_DESCRIPTION:
        columns.append({"header": "Descripción", "cell": lambda item: _description(item, search_term), "td_kwargs": {"style": {"minWidth": "16rem"}}})
    columns += [
        {"header": headers["metric"], "cell": lambda item: _metric_cell(key, item), "td_kwargs": {"className": "text-nowrap"}},
        {"header": headers["date_header"], "cell": lambda item: _format_date(item.get(headers["date_field"])), "td_kwargs": {"className": "text-nowrap"}},
        {"header": headers["extras_header"], "cell": lambda item: _extras(key, item)},
    ]
    return columns


_CLAMP = {"overflow": "hidden", "textOverflow": "ellipsis", "display": "-webkit-box", "-webkitLineClamp": "2", "-webkitBoxOrient": "vertical"}


def _card(key: str, item: dict[str, Any], search_term: str = "") -> dbc.Col:
    """One item as a card: the star and its labels, its name, who publishes it, what it is for, and its figures."""
    headers = HEADERS[key]
    value, note = _metric(key, item)
    title = str(item.get("title") or "Sin título")
    url = item.get("url")
    title_children = highlight_segments(title, search_term) if search_term else title
    badges, texts = _extras_parts(key, item)
    score_title = "Puntuación de mcp.so: búsquedas 50 %, estrellas 35 %, calidad 15 %" if key == "mcpso_top_servers" else None
    header: list[Any] = [_star(item), *[_badge(text, score_title) for text in badges]]
    if texts:
        header.append(html.Span(" · ".join(texts), className="small text-muted ms-auto"))
    who = " · ".join(part for part in (str(item.get("author") or ""), _subtitle(key, item)) if part)
    description = _plain_text(str(item.get("description") or ""))
    body: list[Any] = [
        html.Div(header, className="d-flex align-items-center gap-1 mb-1"),
        html.H6(
            html.A(title_children, href=url, target="_blank", className="text-info text-decoration-none") if url else html.Span(title_children),
            className="card-title mb-1",
            style={"fontSize": "0.9rem", "minHeight": "2.5em", **_CLAMP},
        ),
        html.Div(who or EMPTY, className="card-text text-muted small mb-1"),
    ]
    if description:
        body.append(
            html.Div(highlight_segments(description, search_term) if search_term else description, className="card-text text-muted mb-2", style={"fontSize": "0.8rem", **_CLAMP, "-webkitLineClamp": "3"})
        )
    body += [
        html.Div([html.Span(value, className="fw-semibold"), html.Span(f" · {note}", className="small text-muted") if note else None], className="card-text mb-1"),
        html.Div(f"{headers['date_header']}: {_format_date(item.get(headers['date_field']))}", className="card-text text-muted mb-0", style={"fontSize": "0.75rem"}),
    ]
    # The html.Div wrapper carries data-kg-date (dbc components don't accept wildcards); kg_state.js keys on it for the NUEVO badge.
    wrapper = html.Div(dbc.Card(dbc.CardBody(body), className="h-100"), className="h-100")
    setattr(wrapper, "data-kg-date", garden._kg_date_iso(item))
    return dbc.Col(wrapper, xs=12, sm=6, xl=4, className="mb-3")


def _results(key: str, items: list[dict[str, Any]], search_term: str, view: str) -> Any:
    """One page as a table (the ranking's view) or as cards, each row tagged with the date the NUEVO badge reads."""
    if view == "cards":
        return html.Div([_card(key, item, search_term) for item in items], className="row")
    columns = _columns(key, search_term)
    table = render_items_table(items, columns, empty_message="Sin resultados.", wrap_scroll=False)
    # Set after construction: dbc components reject data-* wildcards given at construction, and Dash serializes
    # them when they are added this way.
    body = next((child for child in table.children if isinstance(child, html.Tbody)), None)
    for row, item in zip(body.children or [] if body is not None else [], items, strict=False):
        setattr(row, "data-kg-date", garden._kg_date_iso(item))  # kg_state.js: the NUEVO badge
    # A header on one line over cells on one line: "Visto por primera vez" broke over three lines at 1280 px.
    head = next((child for child in table.children if isinstance(child, html.Thead)), None)
    header_row = head.children if head is not None else None  # the Thead holds one Tr, not a list
    for th, column in zip(header_row.children if header_row is not None else [], columns, strict=False):
        if "text-nowrap" in str((column.get("td_kwargs") or {}).get("className", "")):
            th.className = "text-nowrap"
    return table


# --- Pages ---


def _total_pages(total: int) -> int:
    return max(1, -(-total // MAX_ITEMS_PER_TAB))


def _pager(search_id: str, page: int, showing: int, total: int, total_pages: int) -> Any:
    """Anterior / Siguiente bar of a subtab, hidden while everything fits on one page.

    Hidden, not absent: the controller of the subtab listens to both buttons, and Dash never runs a callback
    whose Input is not in the page.
    """
    # The buttons never break their text. On a phone the bar wraps with both buttons on the first line and the count
    # under them (stacked one per line it cost 125 px at 390 px); from the small breakpoint up the count sits between
    # the buttons, in the order of the DOM.
    bar = html.Div(
        [
            dbc.Button("← Anterior", id=f"{search_id}-prev", color="secondary", size="sm", disabled=page <= 1, className="text-nowrap"),
            html.Span(f"Se muestran {showing} de {total} · Página {page} de {total_pages}" if total else "Sin elementos.", className="align-middle small text-muted order-last order-sm-0"),
            dbc.Button("Siguiente →", id=f"{search_id}-next", color="secondary", size="sm", disabled=page >= total_pages, className="text-nowrap order-sm-last"),
        ],
        className="d-flex align-items-center flex-wrap gap-2 mb-2",
    )
    return bar if total_pages > 1 else html.Div(bar, hidden=True)


def _ranking_button_ids(source: dict[str, Any]) -> tuple[str, ...]:
    """The ids of the ranking buttons of a source that has several; none for the others."""
    search_id = _search_id(source["source"])
    return tuple(f"{search_id}{_RANKING_BUTTON}{key}" for key in source["rankings"]) if len(source["rankings"]) > 1 else ()


def _target_page(triggered_id: Any, search_id: str, buttons: tuple[str, ...], current_page: int | None, total_pages: int) -> int:
    """The page to show after a trigger: a new search or another ranking starts over, Anterior and Siguiente move one page."""
    if triggered_id in (search_id, f"{search_id}-clear", *buttons):
        page = 1
    else:
        page = int(current_page or 1)
        if triggered_id == f"{search_id}-prev":
            page -= 1
        elif triggered_id == f"{search_id}-next":
            page += 1
    return min(max(page, 1), total_pages)


def _ranking_label(source: dict[str, Any], ranking: str) -> str:
    """How a page names what it shows: the source, and the ranking when the source has several."""
    return f"{source['label']} · {source['titles'][ranking]}" if len(source["rankings"]) > 1 else source["label"]


def _note(key: str, records: list[dict[str, Any]]) -> str:
    """The line under the title of a subtab: what the ranking ranks by, and the figures the source dates itself with."""
    note = NOTES.get(key, "")
    first = records[0] if records else {}
    if key == "mcpso_top_servers" and first.get("data_as_of"):
        note += f" Datos a {first['data_as_of']}."
    if key == "github_mcp_registry" and _is_count(first.get("listed_total")):
        note += f" El registro lista {_format_int(first['listed_total'])} servidores; se muestran los {len(records)} primeros."
    return note


def _header(key: str, records: list[dict[str, Any]], now: datetime, label: str) -> html.Div:
    """What a subtab says of itself above its rows: when the ranking was read, how many records it holds, what it is, and its credit.

    A ranking read more than ``STALE_AFTER`` ago says so: its ETL keeps the last good file when the source refuses.
    """
    stamps = [stamp for stamp in (_parse_iso(record.get("snapshot_at")) for record in records) if stamp]
    stamp = max(stamps) if stamps else None
    read = f"Actualizado: {_format_stamp(stamp)}" if stamp else "Sin lectura guardada"
    children: list[Any] = [html.Div(f"{read} · {len(records)} elementos", className="text-muted small mb-1")]
    note = _note(key, records)
    if note:
        children.append(html.Div(note, className="small text-muted mb-2"))
    config = SKILLS_MCP_SOURCES_CONFIG.get(key) or {}
    if config.get("credit"):
        credit: list[Any] = [html.Span("Fuente:", className="small text-muted"), " ", html.A(config["credit"], href=config.get("credit_url") or None, target="_blank", className="small")]
        if config.get("license"):
            license_text = f"· {config['license']}"
            credit += [
                " ",
                html.A(license_text, href=config.get("license_url") or None, target="_blank", className="small text-muted")
                if config.get("license_url")
                else html.Span(license_text, className="small text-muted"),
            ]
        children.append(html.Div(credit, className="mb-2"))
    if stamp and now - stamp > STALE_AFTER:
        children.append(
            dbc.Alert(f"⚠ {label} no se actualiza desde el {_format_stamp(stamp)}: la fuente dejó de responder o cambió su página. Se muestra la última lista buena.", color="warning", className="mb-2")
        )
    return html.Div(children)


def _page(
    source: dict[str, Any], ranking: str, search_term: str, triggered_id: Any, current_page: int | None, search_id: str, view: str, data: dict[str, list[dict[str, Any]]], now: datetime | None = None
) -> dict[str, Any]:
    """What one subtab shows after a trigger: the page of rows, its pager and the page number."""
    key = source["rankings"][ranking]
    label = _ranking_label(source, ranking)
    records = data.get(key, [])
    items = filter_content(search_term, records, SEARCHABLE_FIELDS) if search_term else list(records)
    total_pages = _total_pages(len(items))
    page = _target_page(triggered_id, search_id, _ranking_button_ids(source), current_page, total_pages)
    page_items = items[(page - 1) * MAX_ITEMS_PER_TAB : page * MAX_ITEMS_PER_TAB]

    top: list[Any] = [_header(key, records, now or datetime.now(UTC), label)]
    if not records:
        top.append(dbc.Alert(f"Sin datos de {label} todavía.", color="info"))
    elif not items:
        top.append(dbc.Alert(f"Ningún elemento de {label} coincide con '{search_term}'.", color="info"))
    else:
        if search_term:
            top.append(dbc.Alert(f"🔎 {len(items)} resultados en {label} para '{search_term}'", color="success", className="mb-3"))
        top.append(_results(key, page_items, search_term, view))
    return {"content": html.Div(top), "pager": _pager(search_id, page, len(page_items), len(items), total_pages), "page": page}


# --- Layout ---


def _ranking_buttons(source: dict[str, Any]) -> dbc.ButtonGroup | None:
    """The buttons that switch between the rankings of a source that has several, the first one filled; ``None`` for every other source.

    A button's id ends in ``-ranking-<ranking>``: the controller reads the ranking off the id of the button that fired.
    """
    if len(source["rankings"]) <= 1:
        return None
    search_id = _search_id(source["source"])
    return dbc.ButtonGroup(
        [dbc.Button(source["titles"][key], id=f"{search_id}{_RANKING_BUTTON}{key}", color="primary" if index == 0 else "secondary", size="sm", n_clicks=0) for index, key in enumerate(source["rankings"])],
        size="sm",
    )


def _shell(source: dict[str, Any]) -> html.Div:
    """What a subtab holds until it is opened: its ranking buttons, its search box, the view toggle, its pager and an empty results container.

    Every id the controller takes is here from the start, and it stays: only the results container is emptied when
    the subtab is left (T-250). The activate store is the exception: it lives in ``_activate_stores``, outside the bar.
    The results container carries the spinner of ``loading_zone`` (T-521), pinned to the window: it shows while the
    controller builds a page.
    """
    search_id = _search_id(source["source"])
    buttons = _ranking_buttons(source)
    toolbar: list[Any] = []
    if buttons is not None:
        toolbar.append(dbc.Col(buttons, xs=12, md="auto", className="mb-2 mb-md-0"))  # on its own row below md, where the search box needs the whole width
    toolbar.append(dbc.Col(create_search_input(input_id=search_id, placeholder=f"Buscar en {source['label']}…", clear_button=True, debounce=SEARCH_DEBOUNCE_MS), width=True))
    toolbar.append(dbc.Col(dbc.Button(VIEW_TOGGLE_LABELS["list"], id=f"{search_id}-view-toggle", color="secondary", size="sm", title="Alternar entre la vista de lista y la de tarjetas"), width="auto"))
    # The page store stays empty until the page is first built; the view and, with several rankings, the ranking on screen have a default.
    stores: list[Any] = [dcc.Store(id=f"{search_id}-page", data=None), dcc.Store(id=f"{search_id}-view", data="list")]
    if buttons is not None:
        stores.append(dcc.Store(id=f"{search_id}{_RANKING_STORE}", data=next(iter(source["rankings"]))))
    return html.Div(
        [
            dbc.Row(toolbar, className="mb-3 align-items-center"),
            html.Div(_pager(search_id, 1, 0, 0, 0), id=f"{search_id}-pager"),
            loading_zone(html.Div(id=f"{search_id}-results", style=RESULTS_STYLE), pinned=True),
            *stores,
        ],
        className="p-3",
    )


def _activate_stores() -> html.Div:
    """The store the dispatcher marks, for every subtab."""
    return html.Div([dcc.Store(id=f"{_search_id(source['source'])}-activate", data=0) for source in SKILLS_MCP_SOURCES], hidden=True)


def render_skills_mcp_tab() -> html.Div:
    """Render the Skills & MCPs tab: one shell per source, the first one open."""
    subtabs = [dbc.Tab(label=source["label"], tab_id=_tab_id(source["source"]), children=_shell(source)) for source in SKILLS_MCP_SOURCES]
    return html.Div(
        [
            html.H3("Skills & MCPs", className="mb-3"),
            dcc.Store(id=SAVE_REQUEST_ID),
            html.Span(id=SAVE_OUTCOME_ID, hidden=True, className="wt-save-outcome"),
            dbc.Tabs(id=TABS_ID, children=subtabs, active_tab=subtabs[0].tab_id),
            _activate_stores(),
        ],
    )


# --- Callbacks ---


def _activation(active_tab: Any, marked: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    """What the dispatcher writes to the activate stores: 1 for the subtab just opened, no_update for the others.

    ``marked`` holds what those stores hold already, in the order of the subtabs. It is not consulted: a subtab
    opened again gets the 1 again, and its controller builds its page once more. The page it had was dropped when
    it was left (T-250), and without that mark an emptied subtab would stay empty: a callback runs on every prop
    update, its value changed or not, which is what wakes the controller.
    """
    return tuple(1 if _tab_id(source["source"]) == active_tab else dash.no_update for source in SKILLS_MCP_SOURCES)


def _ranking_of(component_id: Any, search_id: str) -> str | None:
    """The ranking a component id names when it is one of the subtab's ranking buttons; ``None`` for anything else."""
    if not isinstance(component_id, str):
        return None
    prefix = f"{search_id}{_RANKING_BUTTON}"
    return component_id.removeprefix(prefix) if component_id.startswith(prefix) else None


def _trigger(triggered_id: Any, activated: Any, current_page: int | None, search_id: str, buttons: tuple[str, ...]) -> Any:
    """The id ``_page`` takes as its trigger, or None when the controller has nothing to build.

    A subtab is built whenever the dispatcher marks it: on its first opening, from page 1, and again each time it is
    opened, at the page its store kept, because the page it had was dropped when it was left (T-250). Afterwards
    only its own controls count, and a button Dash inserted or rendered again was not clicked.
    """
    if not activated:
        return None
    if triggered_id == f"{search_id}-activate":
        return triggered_id  # the activation keeps the page of the store, which is empty on the first build: page 1
    if not current_page:
        return None
    if triggered_id in (*buttons, f"{search_id}-view-toggle"):
        return triggered_id if clicked_prop() is not None else None
    if triggered_id in (search_id, f"{search_id}-clear", f"{search_id}-prev", f"{search_id}-next"):
        return triggered_id
    return None


def register_skills_mcp_callbacks(app: dash.Dash) -> None:
    """Register the subtab dispatcher, one controller per source, the prune that keeps one table on the page and the star toggle."""
    stores = [f"{_search_id(source['source'])}-activate" for source in SKILLS_MCP_SOURCES]

    @app.callback(
        [Output(store, "data") for store in stores],
        Input(TABS_ID, "active_tab"),
        [State(store, "data") for store in stores],
        # It also runs when the tab first renders: the subtab in view then is the one to build.
        prevent_initial_call=False,
    )
    def open_subtab(active_tab, *marked):
        """Mark the subtab the bar now shows, every time the bar changes."""
        return _activation(active_tab, marked)

    for source in SKILLS_MCP_SOURCES:
        search_id = _search_id(source["source"])
        label = source["label"]
        buttons = _ranking_button_ids(source)
        ranking_store = f"{search_id}{_RANKING_STORE}"
        # The ranking on screen: the store every other control reads it from, and the fill of each button.
        ranking_outputs = [Output(ranking_store, "data"), *[Output(button, "color") for button in buttons]] if buttons else []
        idle = (dash.no_update,) * (3 + len(ranking_outputs) + 2)

        @app.callback(
            [
                Output(f"{search_id}-results", "children"),
                Output(f"{search_id}-pager", "children"),
                Output(f"{search_id}-page", "data"),
                *ranking_outputs,
                Output(f"{search_id}-view", "data"),
                Output(f"{search_id}-view-toggle", "children"),
            ],
            [
                Input(search_id, "value"),
                Input(f"{search_id}-prev", "n_clicks"),
                Input(f"{search_id}-next", "n_clicks"),
                Input(f"{search_id}-activate", "data"),
                *[Input(button, "n_clicks") for button in buttons],
                Input(f"{search_id}-view-toggle", "n_clicks"),
            ],
            [State(f"{search_id}-page", "data"), State(f"{search_id}-view", "data"), *([State(ranking_store, "data")] if buttons else [])],
            # Idle until the dispatcher marks the subtab; the clear button empties the search box, and that change
            # arrives as a new term.
            prevent_initial_call=True,
        )
        def update_ranking(search_term, _prev, _next, activated, *clicked_then_state, source=source, search_id=search_id, label=label, buttons=buttons, idle=idle):
            """Build a page of the subtab when its first opening or one of its controls asks for it."""
            try:
                # The states come last: past the clicks on the ranking buttons and on the view toggle, the page, the view and, with several rankings, the one on screen.
                current_page, current_view, *current_ranking = clicked_then_state[len(buttons) + 1 :]
                trigger = _trigger(dash.ctx.triggered_id, activated, current_page, search_id, buttons)
                if trigger is None:
                    return idle
                rankings = source["rankings"]
                on_screen = current_ranking[0] if current_ranking and current_ranking[0] in rankings else next(iter(rankings))
                chosen = _ranking_of(dash.ctx.triggered_id, search_id)
                if chosen and chosen == on_screen:
                    return idle  # the ranking on screen was clicked again: the rows are the right ones already
                if chosen and chosen in rankings:
                    on_screen, trigger = chosen, search_id  # another ranking: from its first page
                view = current_view if current_view in VIEWS else "list"
                if trigger == f"{search_id}-view-toggle":
                    view = "cards" if view == "list" else "list"
                built = _page(source, on_screen, (search_term or "").strip(), trigger, current_page, search_id, view, get_rankings())
                ranking_values = (on_screen, *("primary" if name == on_screen else "secondary" for name in rankings)) if buttons else ()
                return (built["content"], built["pager"], built["page"], *ranking_values, view, VIEW_TOGGLE_LABELS[view])
            except Exception as e:  # broad by design: the page must answer even when a record cannot be rendered
                logger.error(f"Error updating the ranking {search_id}: {error_text(e)}")
                return (dbc.Alert(f"Error al cargar {label}: {error_text(e)}", color="danger"), *idle[1:])

        @app.callback(
            Output(search_id, "value", allow_duplicate=True),
            Input(f"{search_id}-clear", "n_clicks"),
            prevent_initial_call=True,
        )
        def clear_ranking_search(n_clicks):
            """The clear button of the search box, as every other subtab has it."""
            return "" if n_clicks else dash.no_update

    # Leaving a subtab drops its page from the page (T-250), as in the garden (T-168). Every Dash answer costs the
    # renderer a pass over the components mounted, and the pages of the subtabs left behind made each answer slower
    # than the one before: one table on the page at a time keeps the cost of the first. A subtab opened again is
    # built again by its controller, at the page, view and ranking its stores kept and with the term still in its
    # search box. Only the results container is emptied: the shell (toolbar, pager, stores) stays, because the
    # controller listens to its controls and Dash never runs a callback whose Input is not in the page. Clientside,
    # so it costs no request; idle on insertion, when there is nothing to drop.
    app.clientside_callback(
        f"""
        function(activeTab) {{
            var tabIds = {json.dumps([_tab_id(source["source"]) for source in SKILLS_MCP_SOURCES])};
            return tabIds.map(function(tabId) {{
                return tabId === activeTab ? window.dash_clientside.no_update : [];
            }});
        }}
        """,
        [Output(f"{_search_id(source['source'])}-results", "children", allow_duplicate=True) for source in SKILLS_MCP_SOURCES],
        Input(TABS_ID, "active_tab"),
        prevent_initial_call=True,
    )

    # Star clicks, sent by kg_state.js to this tab's request store (see knowledge_garden_tab.KG_SAVE_REQUEST_ID)
    @app.callback(
        Output(SAVE_OUTCOME_ID, "children"),
        Input(SAVE_REQUEST_ID, "data"),
        prevent_initial_call=True,
    )
    def toggle_saved_item_callback(request):
        """Persist a star click; answer with the state on disk, for kg_state.js to apply."""
        return garden.toggle_saved_item(request)[1]
