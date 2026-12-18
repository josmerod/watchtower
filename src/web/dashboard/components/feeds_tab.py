"""Feeds tab: what there is to read and listen to (T-131).

Hacker News, Indie Hackers, Medium (general and GenAI), the Kagi Science and Gaming feeds and
Podcasts. The first ones used to be subtabs of News and Podcasts a subtab of the Knowledge
Garden; the user reads them all as one kind of thing, so they got a tab of their own
(2026-11-30).

Like the Knowledge Garden and Scavenging, the layout is a shell per subtab and each table is
built when the subtab is opened (T-136, T-170): a dispatcher on the subtab bar marks the subtab
opened, the controller of that subtab reads its feed and builds its page, and nothing is sent
again when it is opened a second time. Podcasts alone holds thousands of episodes, so every
subtab is paginated.

Rows keep what they had where they came from: the read/unread state of News (``read_state.js``)
and the star and the NUEVO badge of the garden (``kg_state.js``, through the helpers of
``knowledge_garden_tab``).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from src.exceptions.base import error_text
from src.services.data_loader import FEEDS_SOURCES_CONFIG, format_article_date, get_sortable_date, load_data_from_file
from src.utils.logging import get_logger
from src.web.dashboard.components import knowledge_garden_tab as garden
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.news_tab import stale_source_alerts, stale_source_notes, subtab_csv
from src.web.dashboard.components.shared.cache import TTLDataCache
from src.web.dashboard.components.shared.loading import loading_zone
from src.web.dashboard.components.shared.table import paginate, render_items_table, title_cell
from src.web.dashboard.search_utils import create_search_input, filter_content
from src.web.dashboard.source_names import source_name
from src.web.dashboard.trend_utils import get_trending_items_map, match_item_trend, render_trend_badge
from src.web.dashboard.utils import DROPDOWN_LABELS, only_inserted

logger = get_logger(__name__)

# --- Subtabs ---

# Single source of truth for the subtab list; every id of the tab is derived from the source key.
FEEDS_TAB_DEFINITIONS: list[dict[str, str]] = [
    {"label": "Hacker News", "keys": "hackernews"},
    {"label": "Medium", "keys": "medium_general"},
    {"label": "Indie Hackers", "keys": "indiehackers"},
    {"label": "Medium GenAI", "keys": "medium_genai"},
    {"label": "Kagi Science", "keys": "kagi_science"},
    {"label": "Kagi Gaming", "keys": "kagi_gaming"},
    {"label": "Podcasts", "keys": "podcasts"},
]

MAX_ITEMS_PER_TAB = 50  # rows per page: the rest is reached with Anterior / Siguiente
SEARCHABLE_FIELDS = ["title", "name", "full_name", "summary", "description", "source", "source_display_name"]
FEEDS_SEARCH_DEBOUNCE_MS = 400  # the search runs on the server: wait for a pause in typing
TABS_ID = "feeds-source-tabs-main"
RESULTS_STYLE = {"maxHeight": "860px", "overflowY": "auto", "paddingRight": "15px"}
GLOBAL_RESULTS_CAP = 200

# The read/unread toolbar. The classes are what assets/js/read_state.js binds; the ids keep
# this tab's elements apart from the News ones.
MARK_READ_CLASS = "wt-mark-all-read"
TOGGLE_HIDE_CLASS = "wt-toggle-hide-read"
READ_COUNT_CLASS = "wt-read-count"

# Star clicks. The stars are the garden's (see knowledge_garden_tab.KG_SAVE_REQUEST_ID); this
# tab's layout is never in the page with the garden's, so it carries a request store of its own.
FEEDS_SAVE_REQUEST_ID = "feeds-save-request"
FEEDS_SAVE_OUTCOME_ID = "feeds-save-outcome"
FEEDS_SAVED_TAB = "feeds"

_NO_DATE = datetime.min.replace(tzinfo=UTC)  # what get_sortable_date returns for an undated item


def _search_id(key: str) -> str:
    return f"feeds-search-{key}"


def _tab_id(key: str) -> str:
    return f"feeds-tab-{key}"


# --- Data loading ---


def _load_feeds() -> dict[str, list[dict[str, Any]]]:
    """Every feed's items, newest first.

    Each item is a copy carrying ``_feeds_sort`` (the date it is sorted by) and
    ``source_display_name``: computed once per cache period, as the garden does, because
    parsing a date per item on every render cost the garden half a second (T-136).
    """
    feeds = {}
    for key, config in FEEDS_SOURCES_CONFIG.items():
        items = load_data_from_file(config["path"])
        enriched = [{**item, "_feeds_sort": get_sortable_date(item), "source_display_name": _display_source(item, key, config["name"])} for item in items]
        enriched.sort(key=lambda item: item["_feeds_sort"], reverse=True)
        feeds[key] = enriched
    return feeds


def _display_source(item: dict[str, Any], key: str, name: str) -> str:
    """What the Fuente column shows: what the record says of its origin, or the feed's name.

    A Hacker News record names the site it links to and a podcast episode its program, which say
    more than the feed does; the Kagi feeds repeat their own key, which says less. A program is the
    reader's identifier of it: the map gives it the channel's own title, and what the map does not
    know shows as it comes (T-411).
    """
    source = item.get("source")
    return source_name(str(source)) if source and source != key else name


_feeds_cache = TTLDataCache(ttl_seconds=60)


def get_feeds_data(force_refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
    """The items of every feed, newest first (60 s cache)."""
    return _feeds_cache.get(_load_feeds, force_refresh=force_refresh)


# --- Rows ---


def _star(article: dict[str, Any]) -> html.Button:
    return garden._save_button(article, FEEDS_SAVE_REQUEST_ID, FEEDS_SAVED_TAB)


def _meta_line(article: dict[str, Any]) -> html.Div | None:
    """Under a title, what the record says of itself: the votes and the comments of a Hacker News or Indie Hackers post."""
    meta = article.get("metadata")
    if not isinstance(meta, dict):
        return None
    # Hacker News writes points / comments_count; the Indie Hackers site, score / num_comments.
    votes = next((meta[key] for key in ("points", "score") if isinstance(meta.get(key), int)), None)
    comments = next((meta[key] for key in ("comments_count", "num_comments") if isinstance(meta.get(key), int)), None)
    parts = [f"▲ {votes}" if votes is not None else "", f"💬 {comments}" if comments is not None else ""]
    text = " · ".join(part for part in parts if part)
    return html.Div(text, className="small text-muted") if text else None


def _title_cell(article: dict[str, Any], search_term: str) -> html.Div:
    cell = title_cell(article, search_term, url_fields=("url", "link", "html_url", "website"))
    cell.children.append(render_trend_badge(match_item_trend(article, get_trending_items_map())))
    meta = _meta_line(article)
    if meta is not None:
        cell.children.append(meta)
    return cell


def _results_table(items: list[dict[str, Any]], search_term: str = "") -> Any:
    """The table of a page: star, title, source and date, each row tagged for the two client-side scripts."""
    columns = [
        {"header": "", "cell": _star, "td_kwargs": {"style": {"width": "2rem"}}},
        {"header": "Título", "cell": lambda article: _title_cell(article, search_term)},
        {"header": "Fuente", "cell": lambda article: article["source_display_name"]},
        # On one line: a date broke over its time when the title column was wide enough (T-136)
        {"header": "Fecha", "cell": format_article_date, "td_kwargs": {"className": "text-nowrap"}},
    ]
    table = render_items_table(items, columns, empty_message="Sin resultados.", wrap_scroll=False)
    # Set after construction: dbc components reject data-* wildcards given at construction, and Dash
    # serializes them when they are added this way.
    body = next((child for child in table.children if isinstance(child, html.Tbody)), None)
    for row, article in zip(body.children or [] if body is not None else [], items, strict=False):
        setattr(row, "data-item-hash", saved_items.item_hash(article.get("url") or article.get("link"), article.get("title") or article.get("name")))  # read_state.js
        setattr(row, "data-kg-date", garden._kg_date_iso(article))  # kg_state.js: the NUEVO badge
    return table


# --- Pages ---


def _total_pages(total: int) -> int:
    return max(1, -(-total // MAX_ITEMS_PER_TAB))


def _pager(search_id: str, page: int, showing: int, total: int, total_pages: int) -> Any:
    """Anterior / Siguiente bar of a subtab, hidden while everything fits on one page.

    Hidden, not absent: the controller of the subtab listens to both buttons, and Dash never runs a callback
    whose Input is not in the page.
    """
    bar = html.Div(
        [
            dbc.Button("← Anterior", id=f"{search_id}-prev", color="secondary", size="sm", disabled=page <= 1, className="me-2"),
            html.Span(f"Mostrando {showing} de {total} · Página {page} de {total_pages}" if total else "Sin elementos.", className="align-middle me-2 small text-muted"),
            dbc.Button("Siguiente →", id=f"{search_id}-next", color="secondary", size="sm", disabled=page >= total_pages),
        ],
        className="d-flex align-items-center mb-2",
    )
    return bar if total_pages > 1 else html.Div(bar, hidden=True)


def _target_page(triggered_id: Any, search_id: str, current_page: int | None, total_pages: int) -> int:
    """The page to show after a trigger: a new search starts over, Anterior and Siguiente move one page."""
    if triggered_id in (search_id, f"{search_id}-clear"):
        page = 1
    else:
        page = int(current_page or 1)
        if triggered_id == f"{search_id}-prev":
            page -= 1
        elif triggered_id == f"{search_id}-next":
            page += 1
    return min(max(page, 1), total_pages)


def _feeds_page(key: str, search_term: str, triggered_id: Any, current_page: int | None, search_id: str, data: dict[str, list[dict[str, Any]]]) -> tuple[Any, Any, Any]:
    """What one subtab shows after a trigger: the page of rows, its pager and the page number."""
    label = FEEDS_SOURCES_CONFIG[key]["name"]
    items = data.get(key, [])
    if search_term:
        items = filter_content(search_term, items, SEARCHABLE_FIELDS)
    total_pages = _total_pages(len(items))
    page = _target_page(triggered_id, search_id, current_page, total_pages)
    page_items = items[(page - 1) * MAX_ITEMS_PER_TAB : page * MAX_ITEMS_PER_TAB]

    # A feed that stopped publishing says so above its rows (T-176, T-211)
    top: list[Any] = stale_source_alerts(stale_source_notes(key, FEEDS_SOURCES_CONFIG, data))
    if not page_items:
        text = f"Ningún elemento de {label} coincide con '{search_term}'." if search_term else f"Sin datos de {label} todavía."
        return html.Div([*top, dbc.Alert(text, color="info")]), _pager(search_id, page, 0, len(items), total_pages), page
    if search_term:
        top.append(dbc.Alert(f"🔎 {len(items)} resultados en {label} para '{search_term}'", color="success", className="mb-3"))
    return html.Div([*top, _results_table(page_items, search_term)]), _pager(search_id, page, len(page_items), len(items), total_pages), page


def _published_within(article: dict[str, Any], seconds: int | None, now: datetime) -> bool:
    """Whether an item was published within ``seconds`` of ``now``; an undated item was not."""
    if seconds is None:
        return True
    published = article["_feeds_sort"]
    if published == _NO_DATE:
        return False
    reference = now if published.tzinfo else now.replace(tzinfo=None)
    return (reference - published).total_seconds() <= seconds


def global_search_content(search_term: str | None, date_range: str | None, data: dict[str, list[dict[str, Any]]]) -> Any:
    """What the "🔎 Global" subtab shows: every feed searched at once, one table, newest first."""
    term = (search_term or "").strip()
    if not term:
        return dbc.Alert("Escribe un término para comenzar.", color="secondary")
    days = date_range or ""
    seconds = {"7d": 7 * 86400, "30d": 30 * 86400}.get(days)
    now = datetime.now(UTC)
    results = [article for items in data.values() for article in items if _published_within(article, seconds, now)]
    results = filter_content(term, results, SEARCHABLE_FIELDS)
    results.sort(key=lambda article: article["_feeds_sort"], reverse=True)
    if not results:
        return dbc.Alert(f"Sin resultados para '{term}' en los feeds.", color="info")
    sources_hit = {article["source_display_name"] for article in results}
    shown = results[:GLOBAL_RESULTS_CAP]
    note = f" (últimos {days[:-1]} días)" if seconds else ""
    if len(shown) < len(results):
        note += f"; se listan los {len(shown)} más recientes"
    header = dbc.Alert(f"🔎 {len(results)} resultados de {len(sources_hit)} fuentes para '{term}'{note}", color="success", className="mb-3")
    return html.Div([header, html.Div(_results_table(shown, term), style=RESULTS_STYLE)])


# --- Layout ---

IDLE = (dash.no_update, dash.no_update, dash.no_update)  # what a controller answers when it has nothing to build


def _shell(tab_def: dict[str, str]) -> html.Div:
    """What a subtab holds until it is opened: its search box, its export button, its pager and an empty results container.

    Every id the controller takes is here from the start. The activate store is the exception: it lives in
    ``_activate_stores``, with those of the subtabs that are not in view. The results container carries the spinner
    of ``loading_zone`` (T-521), pinned to the window: it shows while the controller builds a page.
    """
    key = tab_def["keys"]
    search_id = _search_id(key)
    return html.Div(
        [
            dbc.Row(
                [
                    dbc.Col(create_search_input(input_id=search_id, placeholder=f"Buscar en {tab_def['label']}…", clear_button=True, debounce=FEEDS_SEARCH_DEBOUNCE_MS), width=True),
                    dbc.Col(
                        dbc.Button("⬇ CSV", id={"type": "feeds-export", "keys": key}, color="secondary", size="sm", title="Exportar el feed a CSV"),
                        width="auto",
                    ),
                ],
                className="mb-3 align-items-center",
            ),
            html.Div(_pager(search_id, 1, 0, 0, 0), id=f"{search_id}-pager"),
            loading_zone(html.Div(id=f"{search_id}-results", style=RESULTS_STYLE), pinned=True),
            dcc.Store(id=f"{search_id}-page", data=None),  # empty until the page is first built
        ],
        className="p-3",
    )


def _activate_stores() -> html.Div:
    """The store the dispatcher marks, for every subtab."""
    return html.Div([dcc.Store(id=f"{_search_id(tab_def['keys'])}-activate", data=0) for tab_def in FEEDS_TAB_DEFINITIONS], hidden=True)


def _toolbar() -> html.Div:
    """Mark what is shown as read, hide what was read, and how many are (see assets/js/read_state.js)."""
    return html.Div(
        [
            html.Button(
                "👁 Marcar mostrados como leído",
                id="feeds-mark-all-read",
                className=f"btn btn-sm btn-outline-secondary me-2 {MARK_READ_CLASS}",
                title="Marca los elementos mostrados como leídos (persiste en este navegador)",
            ),
            html.Button("🙈 Ocultar leídos: NO", id="feeds-toggle-hide-read", className=f"btn btn-sm btn-outline-secondary me-2 {TOGGLE_HIDE_CLASS}"),
            html.Span(id="feeds-read-count", className=f"text-muted small {READ_COUNT_CLASS}"),
        ],
        className="mb-2",
    )


def _build_global_search_tab() -> dbc.Tab:
    """The "🔎 Global" subtab: one query across every feed."""
    return dbc.Tab(
        label="🔎 Global",
        tab_id="feeds-tab-global",
        children=html.Div(
            [
                dbc.Row(
                    [
                        dbc.Col(
                            # dbc.Input is the <input> itself; dcc.Input puts the class on a wrapper and leaves a 211 px box inside it (T-289)
                            dbc.Input(id="feeds-global-search-input", type="text", placeholder="Buscar en todos los feeds… (ej. rust, zfs, minecraft)", debounce=True, className="form-control-lg"),
                            xs=12,
                            md=8,
                        ),
                        dbc.Col(
                            dcc.Dropdown(
                                id="feeds-global-range",
                                options=[{"label": "Últimos 7 días", "value": "7d"}, {"label": "Últimos 30 días", "value": "30d"}, {"label": "Todo", "value": "all"}],
                                value="all",
                                clearable=False,
                                labels=DROPDOWN_LABELS,
                            ),
                            xs=12,
                            md=4,
                        ),
                    ],
                    className="mb-3",
                ),
                html.Div(
                    dbc.Alert(f"Escribe un término para buscar en los {len(FEEDS_SOURCES_CONFIG)} feeds a la vez. Los resultados van en una sola tabla con su fuente.", color="secondary"),
                    id="feeds-global-results",
                ),
            ],
            className="p-3",
        ),
    )


def render_feeds_tab() -> html.Div:
    """Render the Feeds tab: the read/unread toolbar and one shell per feed, the first one open, Global last."""
    subtabs = [dbc.Tab(label=tab_def["label"], tab_id=_tab_id(tab_def["keys"]), children=_shell(tab_def)) for tab_def in FEEDS_TAB_DEFINITIONS]
    subtabs.append(_build_global_search_tab())
    return html.Div(
        [
            html.H3("Feeds", className="mb-3"),
            _toolbar(),
            dcc.Download(id="feeds-export-download"),
            dcc.Store(id=FEEDS_SAVE_REQUEST_ID),
            html.Span(id=FEEDS_SAVE_OUTCOME_ID, hidden=True, className="wt-save-outcome"),
            dbc.Tabs(id=TABS_ID, children=subtabs, active_tab=subtabs[0].tab_id),
            _activate_stores(),
        ],
    )


# --- Callbacks ---


def _feeds_activation(active_tab: Any, marked: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    """What the dispatcher writes to the activate stores: 1 for the subtab just opened, no_update for the others.

    ``marked`` holds what those stores hold already, in the order of the subtabs. A subtab opened again is
    left alone, so its controller is not woken for a page it already built.
    """
    activation = []
    for position, tab_def in enumerate(FEEDS_TAB_DEFINITIONS):
        opening = _tab_id(tab_def["keys"]) == active_tab
        already = position < len(marked) and bool(marked[position])
        activation.append(1 if opening and not already else dash.no_update)
    return tuple(activation)


def _feeds_trigger(triggered_id: Any, activated: Any, current_page: int | None, search_id: str) -> Any:
    """The id ``_feeds_page`` takes as its trigger, or None when the controller has nothing to build.

    A subtab is built when the dispatcher first marks it and its page store is still empty. Afterwards only
    its own controls count, and being marked again changes nothing.
    """
    if not activated:
        return None
    if triggered_id == f"{search_id}-activate":
        return search_id if not current_page else None  # the first build starts at page 1
    if current_page and triggered_id in (search_id, f"{search_id}-clear", f"{search_id}-prev", f"{search_id}-next"):
        return triggered_id
    return None


def register_feeds_callbacks(app) -> None:
    """Register the subtab dispatcher, one controller per feed, the export, the global search and the star toggle."""
    stores = [_search_id(tab_def["keys"]) + "-activate" for tab_def in FEEDS_TAB_DEFINITIONS]

    @app.callback(
        [Output(store, "data") for store in stores],
        Input(TABS_ID, "active_tab"),
        [State(store, "data") for store in stores],
        # It also runs when the tab first renders: the subtab in view then is the one to build.
        prevent_initial_call=False,
    )
    def open_subtab(active_tab, *marked):
        """Mark the subtab the bar now shows, unless its store is marked already."""
        return _feeds_activation(active_tab, marked)

    for tab_def in FEEDS_TAB_DEFINITIONS:
        key = tab_def["keys"]
        search_id = _search_id(key)

        @app.callback(
            Output(f"{search_id}-results", "children"),
            Output(f"{search_id}-pager", "children"),
            Output(f"{search_id}-page", "data"),
            Input(search_id, "value"),
            Input(f"{search_id}-prev", "n_clicks"),
            Input(f"{search_id}-next", "n_clicks"),
            Input(f"{search_id}-activate", "data"),
            State(f"{search_id}-page", "data"),
            # Idle until the dispatcher marks the subtab; the clear button
            # empties the search box, and that change arrives as a new term.
            prevent_initial_call=True,
        )
        def update_feed(search_term, _prev, _next, activated, current_page, key=key, search_id=search_id):
            """Build a page of the subtab when its first opening or one of its controls asks for it."""
            try:
                trigger = _feeds_trigger(dash.ctx.triggered_id, activated, current_page, search_id)
                if trigger is None:
                    return IDLE
                return _feeds_page(key, (search_term or "").strip(), trigger, current_page, search_id, get_feeds_data())
            except Exception as e:  # broad by design: the page must answer even when a record cannot be rendered
                logger.error(f"Error updating the feed {search_id}: {error_text(e)}")
                return dbc.Alert(f"Error al cargar el feed: {error_text(e)}", color="danger"), dash.no_update, dash.no_update

        @app.callback(
            Output(search_id, "value", allow_duplicate=True),
            Input(f"{search_id}-clear", "n_clicks"),
            prevent_initial_call=True,
        )
        def clear_feed_search(n_clicks):
            if n_clicks:
                return ""
            return dash.no_update

    @app.callback(
        Output("feeds-export-download", "data"),
        Input({"type": "feeds-export", "keys": dash.ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def export_feed(_n_clicks):
        """Download the clicked subtab's feed as CSV."""
        if only_inserted():  # the export buttons as the subtab renders them, none clicked
            return dash.no_update
        try:
            return subtab_csv(dash.ctx.triggered_id["keys"], FEEDS_SOURCES_CONFIG, get_feeds_data(), "watchtower_feeds") or dash.no_update
        except Exception as e:
            logger.error(f"Error exporting a feed: {error_text(e)}")
            return dash.no_update

    @app.callback(
        Output("feeds-global-results", "children"),
        [Input("feeds-global-search-input", "value"), Input("feeds-global-range", "value")],
        prevent_initial_call=True,
    )
    def feeds_global_search(search_term, date_range):
        """Search every feed at once and render one table."""
        try:
            return global_search_content(search_term, date_range, get_feeds_data())
        except Exception as e:
            logger.error(f"Error in the Feeds global search: {error_text(e)}")
            return dbc.Alert(f"Error en la búsqueda global: {error_text(e)}", color="danger")

    # Star clicks, sent by kg_state.js to this tab's request store (see knowledge_garden_tab.KG_SAVE_REQUEST_ID)
    @app.callback(
        Output(FEEDS_SAVE_OUTCOME_ID, "children"),
        Input(FEEDS_SAVE_REQUEST_ID, "data"),
        prevent_initial_call=True,
    )
    def toggle_saved_item_callback(request):
        """Persist a star click; answer with the state on disk, for kg_state.js to apply."""
        return garden.toggle_saved_item(request)[1]
