"""Shopping + Scavenging Tab Component for Watchtower Dashboard
Improved with premium table layout, clickable links, and search functionality.

Sources are config-driven via SCAVENGING_SOURCES (mirroring the News tab
pattern): each entry declares the canonical output file written by its
goldigging ETL, and most of them a deprecated legacy fallback under
data/scavenging/ as well, so historical server data keeps rendering until
each ETL's next run refreshes the canonical file. Viajeros Piratas has no
fallback (T-417): nothing had rewritten its old file since 2026-08-28, and
the tab showed those offers whenever the canonical file was missing. Epic
free reads the free games of the week through the JSON API of Free To Keep,
the route that answers a client without a browser (T-157).

Since T-148 (2026-11-30) the tab is «Shopping + Scavenging»: what used to be
the Deals tab of its own (Lifetimo) is a subtab here, and so is Product Hunt,
which reads the keyless front-page feed the Tech Radar also reads (T-132).
The ETL that used to feed the Product Hunt subtab of the Knowledge Garden
never produced a record without a token and left the cycle with it.
Uneed, the launches of uneed.best, is one too (T-362): its ETL had written
since February 2026 with nothing reading it.

The layout is a shell per source and each subtab is built when it is opened
(T-170). The layout used to carry the first page of every source and every
file whole in a store: 3.9 MB in one response in production, for the one
subtab in view. Now a dispatcher on the subtab bar marks the subtab opened,
the controller of that subtab reads its file and builds its page, and nothing
is sent again when it is opened a second time.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

from src.exceptions.base import error_text
from src.services.data_loader import (
    format_article_date as format_article_date_shared,
)
from src.services.data_loader import (
    get_sortable_date,
    load_data_from_file,
)
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.loading import loading_zone
from src.web.dashboard.components.shared.table import (
    pagination_controls,
    render_items_table,
    text_cell,
    title_cell,
)
from src.web.dashboard.search_utils import (
    create_search_input,
    filter_content,
)
from src.web.dashboard.source_names import source_name
from src.web.dashboard.utils import get_data_path

# Set up logging
logger = get_logger(__name__)

# --- Source configuration ---


def _iso(value: Any) -> str:
    """Coerce a datetime-or-string field into an ISO string for display/sorting."""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value or "")


def _adapt_travel_deal(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a TravelDeal dump (canonical viajeros_piratas output) for display.

    The file holds one shape only: every record is a TravelDeal, with its
    ``deal_id`` and its ``published_at``. The display shape of before came from
    the deprecated file under data/scavenging/, which the tab no longer reads
    (T-417), so no record is passed through unchanged.
    """
    price = item.get("price")
    price_label = f"{price}€" if isinstance(price, (int, float)) and price > 0 else item.get("raw_price", "")
    return {
        "title": item.get("title", ""),
        "link": str(item.get("url") or ""),
        "published": _iso(item.get("published_at")),
        "summary": item.get("description") or "",
        "category": "viajeros_piratas",
        "source": item.get("source", "viajeros_piratas"),
        "price": price_label,
        "deal_type": item.get("category", "other"),
        "currency": item.get("currency", "EUR"),
    }


def _adapt_gumroad_product(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a GumroadProduct dump (canonical gumroad_scraper output) for display.

    Legacy scavenging-shaped records (the deprecated fallback file) pass
    through unchanged so both paths render identically.
    """
    if "product_id" not in item and "name" not in item:
        return item
    return {
        "title": item.get("name", ""),
        "link": str(item.get("url") or ""),
        "published": _iso(item.get("fetched_at")),
        "summary": item.get("description") or "",
        "category": "gumroad_free",
        "source": "gumroad_scraper",
        "price": item.get("price", ""),
        "seller": item.get("seller"),
    }


_LIFETIMO_TAGS_SHOWN = 3
_PRODUCT_HUNT_TOPICS_SHOWN = 3
_UNEED_TOPICS_SHOWN = 3


def _adapt_lifetimo_deal(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Lifetimo deal for display: its description as the summary, its first tags as the type."""
    if "deal_id" not in item:
        return item
    tags = [str(tag) for tag in (item.get("categories") or []) if isinstance(tag, str) and tag.strip()]
    return {
        "title": item.get("title", ""),
        "link": str(item.get("url") or ""),
        "published": _iso(item.get("published_at")),
        "summary": item.get("description") or "",
        "category": ", ".join(tags[:_LIFETIMO_TAGS_SHOWN]) + ("…" if len(tags) > _LIFETIMO_TAGS_SHOWN else ""),
        "source": item.get("source", "lifetimo"),
        "deal_type": "Lifetime deal",
    }


def _adapt_product_hunt(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a launch of the keyless Product Hunt feed: a readable source and its topics as the type."""
    if item.get("platform") != "product_hunt":
        return item
    topics = [str(tag) for tag in (item.get("categories") or []) if isinstance(tag, str) and tag.strip()]
    return {
        "title": item.get("title", ""),
        "link": str(item.get("link") or item.get("url") or ""),
        "published": _iso(item.get("published")),
        "summary": item.get("summary") or "",
        "category": ", ".join(topics[:_PRODUCT_HUNT_TOPICS_SHOWN]) + ("…" if len(topics) > _PRODUCT_HUNT_TOPICS_SHOWN else ""),
        "source": "Product Hunt",
        "deal_type": "Launch",
    }


def _adapt_uneed_product(item: dict[str, Any]) -> dict[str, Any]:
    """Normalize a launch of uneed.best: a readable source, its tagline as the summary and its topics as the category a search reads.

    The date is the time of the run that read the page (``created_at``): the ETL knows of no launch date, so every record of a file carries the same one.
    """
    if item.get("platform") != "uneed.best":
        return item
    topics = [tag.strip() for tag in (item.get("topics") or []) if isinstance(tag, str) and tag.strip()]
    return {
        "title": item.get("name", ""),
        "link": str(item.get("url") or ""),
        "published": _iso(item.get("created_at")),
        "summary": item.get("tagline") or item.get("description") or "",
        "category": ", ".join(topics[:_UNEED_TOPICS_SHOWN]) + ("…" if len(topics) > _UNEED_TOPICS_SHOWN else ""),
        "source": "Uneed",
        "deal_type": "Launch",
    }


# Canonical path first; the data/scavenging/ entry is the deprecated legacy
# fallback (T-067, 2026-08) kept only so historical server files keep
# rendering until each ETL's next run writes its canonical output. Viajeros
# Piratas alone has none (T-417), as its entry says.
SCAVENGING_SOURCES: list[dict[str, Any]] = [
    {
        "key": "audiobooks",
        "label": "Audiobooks",
        "category": "audiobooks",
        "paths": [
            get_data_path("goldigging_scavenging", "output", "audiobooks_rss_entries.json"),
            get_data_path("scavenging", "audiobooks_rss_entries.json"),  # deprecated fallback
        ],
    },
    {
        # The key sorts right after audiobooks, so the feed sits next to it and Audible stays the subtab in view when
        # the tab opens. Its ETL writes nothing without ABTORRENTS_RSS_URL, so without the variable there is no subtab (T-135).
        # A tracker tells its torrents apart in the query string of their links (?id=), which the shared loader drops
        # when it tells records apart: read without that step, or the subtab shows one torrent.
        "key": "audiobooks_abtorrents",
        "label": "ABTorrents",
        "category": "abtorrents",
        "dedupe": False,
        "paths": [get_data_path("goldigging_scavenging", "output", "abtorrents_rss_entries.json")],
    },
    {
        "key": "courses",
        "label": "Courses",
        "category": "courses",
        "paths": [
            get_data_path("goldigging_scavenging", "output", "courses_rss_entries.json"),
            get_data_path("scavenging", "courses_rss_entries.json"),  # deprecated fallback
        ],
    },
    {
        "key": "audible",
        "label": "Audible",
        "category": "audible",
        "paths": [
            get_data_path("audible_releases", "output", "audible_releases_latest.json"),
            get_data_path("scavenging", "audible_rss_entries.json"),  # deprecated fallback
        ],
    },
    {
        "key": "gumroad_free",
        "label": "Gumroad free",
        "category": "gumroad_free",
        "adapter": _adapt_gumroad_product,
        "paths": [
            get_data_path("gumroad_scraper", "output", "gumroad_free_products.json"),
            get_data_path("scavenging", "gumroad_free_products.json"),  # deprecated fallback
        ],
    },
    {
        # No fallback (T-417): the old file under data/scavenging/ has had no writer since 2026-08-28, and read whenever this
        # one was missing it showed the offers of August. Without its file the source is empty, like any other.
        "key": "viajeros_piratas",
        "label": "Viajeros piratas",
        "category": "viajeros_piratas",
        "adapter": _adapt_travel_deal,
        "paths": [get_data_path("viajeros_piratas", "output", "viajeros_piratas_deals.json")],
    },
    {
        "key": "humble_books",
        "label": "Humble books",
        "category": "humble_books",
        "paths": [
            get_data_path("humble_books", "output", "humble_books_latest.json"),
            get_data_path("scavenging", "humble_books.json"),  # deprecated fallback
        ],
    },
    {
        "key": "epic_free",
        "label": "Epic free",
        "category": "epic_free",
        # The offers of the week through Free To Keep's JSON API: Epic's own storefront answers a bot challenge (T-157).
        "paths": [
            get_data_path("epic_free_games", "output", "epic_free_games_latest.json"),
            get_data_path("scavenging", "epic_free_games.json"),  # deprecated fallback
        ],
    },
    {
        # Was the Deals tab of its own until T-148 (2026-11-30).
        "key": "lifetimo",
        "label": "Lifetimo",
        "category": "lifetimo",
        "adapter": _adapt_lifetimo_deal,
        "paths": [get_data_path("deals", "lifetimo_deals.json")],
    },
    {
        # The keyless front-page feed, the file the Tech Radar reads too (T-132).
        "key": "product_hunt",
        "label": "Product Hunt",
        "category": "product_hunt",
        "adapter": _adapt_product_hunt,
        "paths": [get_data_path("news", "producthunt_radar_latest.json")],
    },
    {
        # The launches of uneed.best, which its ETL wrote from February 2026 until this entry (T-362).
        "key": "uneed",
        "label": "Uneed",
        "category": "uneed",
        "adapter": _adapt_uneed_product,
        "paths": [get_data_path("uneed", "uneed_latest.json")],
    },
]

# --- Data Loading ---


def _resolve_source_file(source: dict[str, Any]) -> Path | None:
    """Return the first existing path for a source (canonical first, legacy fallback second)."""
    for raw_path in source["paths"]:
        candidate = Path(raw_path)
        if candidate.is_file():
            return candidate
    return None


def _read_records(path: Path) -> list[dict[str, Any]]:
    """The records of a file as they were written, duplicates included, for a source marked ``dedupe: False``.

    The shared loader tells records apart by their link without its query string. That is right for a news feed
    and wrong for a tracker, whose links differ only by ``?id=``: there it keeps one record out of a hundred.
    """
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return []
    if isinstance(data, dict):
        data = next((data[key] for key in ("articles", "items", "models") if isinstance(data.get(key), list)), None)
    return [record for record in data if isinstance(record, dict)] if isinstance(data, list) else []


def discover_categories() -> dict[str, Path]:
    """Return a mapping of category key -> resolved JSON path, for the sources that have a file."""
    try:
        categories: dict[str, Path] = {}
        for source in SCAVENGING_SOURCES:
            resolved = _resolve_source_file(source)
            if resolved is not None:
                categories[source["key"]] = resolved

        logger.info(f"Discovered {len(categories)} scavenging categories: {list(categories.keys())}")
        return categories
    except Exception as e:
        logger.error(f"Error discovering categories: {error_text(e)}")
        return {}


def get_scavenging_data(category_key: str) -> list[dict[str, Any]]:
    """Load data for a specific category, normalized for display."""
    source = next((s for s in SCAVENGING_SOURCES if s["key"] == category_key), None)
    if source is None:
        return []

    resolved = _resolve_source_file(source)
    if resolved is None:
        return []

    records = _read_records(resolved) if source.get("dedupe") is False else load_data_from_file(str(resolved))
    adapter = source.get("adapter")
    if adapter is not None:
        records = [adapter(record) for record in records]

    # Config category as a display fallback for sparse records (badges/search).
    for record in records:
        if not record.get("category"):
            record["category"] = source["category"]
    return records


# --- Layout Generation ---

MAX_ITEMS_PER_TAB = 100  # rows per page: the rest is reached with Prev / Next
SEARCHABLE_FIELDS = ["title", "summary", "source", "seller", "deal_type", "category"]
SCAVENGING_SEARCH_DEBOUNCE_MS = 400  # the search runs on the server now: wait for a pause in typing
TABS_ID = "scavenging-main-tabs"
RESULTS_STYLE = {"maxHeight": "800px", "overflowY": "auto"}


def _search_id(key: str) -> str:
    return f"scavenging-search-{key}"


def _tab_id(key: str) -> str:
    return f"tab-scavenging-{key}"


def _source_name(item: dict[str, Any]) -> str:
    """The name of the source of ``item`` when its ``source`` is a key the map knows, and what it carries otherwise; nothing without one.

    The aggregator of Audiobooks and Courses writes the key of its listing as the source, and the ETL of Audible the name
    of its module. The key is data and stays on the entry: the card and the search read the name beside it.
    """
    source = item.get("source")
    return source_name(source) if isinstance(source, str) and source else ""


def _source_line(item: dict[str, Any]) -> str | None:
    """«Fuente: …», the line under the title of an entry: the name of its source when its ``source`` is a key, and no line without one."""
    source = item.get("source")
    if not source:
        return None
    return f"Fuente: {_source_name(item) if isinstance(source, str) else source}"


def _searched(records: list[dict[str, Any]], term: str) -> list[dict[str, Any]]:
    """The records a search of a subtab shows: those the shared filter finds over the fields, and those found by the name of their source.

    The card says «IPTorrents» where the entry carries ``ipt``, and a word of that name is in no field: the search reads
    it besides the key. The order of ``records`` is kept, and no record is written.
    """
    found = filter_content(term, records, SEARCHABLE_FIELDS)
    if len(found) == len(records):
        return found
    matched = {id(record) for record in found}
    lowered = term.lower()
    return [record for record in records if id(record) in matched or lowered in _source_name(record).lower()]


def create_scavenging_table(items, search_term: str = ""):
    """Create the scavenging table via the shared builder (spec 15 M1).

    Title/summary cells render with real highlight marks when searching
    (see search_utils.highlight_segments).
    """
    columns = [
        {
            "header": "Título / Recurso",
            "cell": lambda item: title_cell(
                item,
                search_term,
                title_fields=("title",),
                url_fields=("link", "url"),
                subtitle=_source_line(item),
            ),
        },
        {"header": "Detalles", "cell": lambda item: _details_cell(item, search_term)},
        {"header": "Precio/Tipo", "cell": _scavenging_price_badges},
        # The date of the entry: when an Audible release or a bundle launched, not the day it was read.
        {"header": "Fecha", "cell": lambda item: str(format_article_date_shared(item)), "td_kwargs": {"className": "text-nowrap font-monospace small"}},
    ]
    return render_items_table(items, columns, empty_message="No hay entradas que coincidan con tu búsqueda.", wrap_scroll=False)


def _details_cell(item: dict[str, Any], search_term: str) -> html.Div:
    """The summary, and the shop links a record carries.

    Humble books name one per bundle they are in; the title links to the
    book's page on the index site, which is what keeps one row per book.
    """
    summary = item.get("summary") if isinstance(item.get("summary"), str) else str(item.get("summary", ""))
    links = item.get("humble_urls") or []
    return html.Div(
        [
            text_cell(summary, search_term, className="small", style={"maxWidth": "400px", "whiteSpace": "normal"}),
            *[html.A("Humble ↗" if len(links) == 1 else f"Humble {n} ↗", href=url, target="_blank", rel="noopener noreferrer", className="small ms-2") for n, url in enumerate(links, 1)],
        ]
    )


def _scavenging_price_badges(item):
    """Price + deal-type badges for the scavenging table."""
    badges = []
    price = item.get("price", "N/A")
    if price and price != "N/A":
        badges.append(dbc.Badge(f"💰 {price}", color="success", className="me-1"))
    deal_type = item.get("deal_type") or item.get("category", "General")
    if deal_type:
        badges.append(dbc.Badge(str(deal_type).upper(), color="primary", className="me-1"))
    return html.Div(badges)


def _total_pages(total: int) -> int:
    return max(1, -(-total // MAX_ITEMS_PER_TAB))


def _pager(search_id: str, page: int, total: int) -> Any:
    """Prev / Next bar of one subtab, hidden while everything fits on one page.

    Hidden, not absent: the controller of the subtab listens to both buttons, and Dash never runs a callback whose
    Input is not in the page. With an empty pager, a source of 100 records or fewer had no search at all.
    """
    total_pages = _total_pages(total)
    showing = min(MAX_ITEMS_PER_TAB, total - (page - 1) * MAX_ITEMS_PER_TAB)
    bar = pagination_controls(search_id, page=page, total_pages=total_pages, showing=showing, total=total, id_prefix=search_id)
    return html.Div(bar, hidden=True) if total_pages == 1 else bar


def _target_page(triggered_id: Any, search_id: str, current_page: int | None, total_pages: int) -> int:
    """The page to show after a trigger: a new search starts over, Prev and Next move one page."""
    if triggered_id in (search_id, f"{search_id}-clear"):
        page = 1
    else:
        page = int(current_page or 1)
        if triggered_id == f"{search_id}-prev":
            page -= 1
        elif triggered_id == f"{search_id}-next":
            page += 1
    return min(max(page, 1), total_pages)


def _shell(source: dict[str, Any]) -> html.Div:
    """What a subtab holds until it is opened: its search box, its pager and an empty results container.

    Every id the controller takes is here from the start, and the pager keeps its two buttons even where they will
    not be shown: Dash never runs a callback whose Input is not in the page. The activate store is the exception:
    it lives in ``_activate_stores``, with those of the sources that have no subtab yet. The results container
    carries the spinner of ``loading_zone`` (T-521), pinned to the window: it shows while the controller builds a page.
    """
    search_id = _search_id(source["key"])
    return html.Div(
        [
            dbc.Row(
                dbc.Col(
                    create_search_input(input_id=search_id, placeholder=f"Buscar en {source['label']}…", clear_button=True, debounce=SCAVENGING_SEARCH_DEBOUNCE_MS),
                    width=True,
                ),
                className="mb-3 mt-3",
            ),
            html.Div(_pager(search_id, 1, 0), id=f"{search_id}-pager"),
            loading_zone(html.Div(id=f"{search_id}-results", style=RESULTS_STYLE), pinned=True),
            dcc.Store(id=f"{search_id}-page", data=None),  # empty until the page is first built
        ],
        className="p-3",
    )


def _activate_stores() -> html.Div:
    """The store the dispatcher marks, for every source whether or not its subtab is on the page.

    Dash refuses to run a callback while any of its Outputs is missing from the page. With only the stores of the
    subtabs rendered, the dispatcher never ran where a source had no file yet, and no subtab was built at all.
    """
    return html.Div([dcc.Store(id=f"{_search_id(source['key'])}-activate", data=0) for source in SCAVENGING_SOURCES], hidden=True)


def render_scavenging_tab() -> html.Div:
    """Render the Shopping + Scavenging tab layout: one shell per source, in key order, the first one open."""
    with_a_file = {source["key"]: source for source in SCAVENGING_SOURCES if _resolve_source_file(source) is not None}
    if not with_a_file:
        # The title stays: a tab that is only an alert reads as a broken page.
        return html.Div([html.H3("🛒 Shopping + Scavenging", className="mb-4"), dbc.Alert("No hay datos de ofertas todavía. Ejecuta los ETL.", color="warning")], className="p-4")

    subtabs = [dbc.Tab(label=source["label"], tab_id=_tab_id(key), children=_shell(source)) for key, source in sorted(with_a_file.items())]

    return html.Div(
        [
            html.H3("🛒 Shopping + Scavenging", className="mb-4"),
            html.P("Recursos gratuitos, audiolibros, lanzamientos y ofertas, vigilados automáticamente.", className="text-muted"),
            dbc.Tabs(id=TABS_ID, children=subtabs, active_tab=subtabs[0].tab_id),
            _activate_stores(),
        ],
        className="p-4",
    )


IDLE = (dash.no_update, dash.no_update, dash.no_update)  # what a controller answers when it has nothing to build


def _scavenging_activation(active_tab: Any, marked: tuple[Any, ...] = ()) -> tuple[Any, ...]:
    """What the dispatcher writes to the activate stores: 1 for the subtab just opened, no_update for the others.

    ``marked`` holds what those stores hold already, in the order of the sources. A subtab opened again is
    left alone, so its controller is not woken for a page it already built.
    """
    activation = []
    for position, source in enumerate(SCAVENGING_SOURCES):
        opening = _tab_id(source["key"]) == active_tab
        already = position < len(marked) and bool(marked[position])
        activation.append(1 if opening and not already else dash.no_update)
    return tuple(activation)


def _scavenging_trigger(triggered_id: Any, activated: Any, current_page: int | None, search_id: str) -> Any:
    """The id ``_scavenging_page`` takes as its trigger, or None when the controller has nothing to build.

    A subtab is built when the dispatcher first marks it and its page store is still empty. Afterwards only its
    own controls count, and being marked again changes nothing.
    """
    if not activated:
        return None
    if triggered_id == f"{search_id}-activate":
        return search_id if not current_page else None  # the first build starts at page 1
    if current_page and triggered_id in (search_id, f"{search_id}-clear", f"{search_id}-prev", f"{search_id}-next"):
        return triggered_id
    return None


def register_scavenging_callbacks(app) -> None:
    """Register the subtab dispatcher, one controller per source, and the clear buttons.

    One controller per source, registered whether or not its file exists yet: a subtab whose data shows up
    after startup would otherwise have no search.
    """
    sources = SCAVENGING_SOURCES
    if not sources:
        return
    stores = [f"{_search_id(source['key'])}-activate" for source in sources]

    @app.callback(
        [Output(store, "data") for store in stores],
        Input(TABS_ID, "active_tab"),
        [State(store, "data") for store in stores],
        # It also runs when the tab first renders: the subtab in view then is the one to build.
        prevent_initial_call=False,
    )
    def open_subtab(active_tab, *marked):
        """Mark the subtab the bar now shows, unless its store is marked already."""
        return _scavenging_activation(active_tab, marked)

    for source in sources:
        key = source["key"]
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
        def update_scavenging_page(search_term, _prev, _next, activated, current_page, key=key, search_id=search_id):
            """Build a page of the subtab when its first opening or one of its controls asks for it."""
            try:
                trigger = _scavenging_trigger(dash.ctx.triggered_id, activated, current_page, search_id)
                if trigger is None:
                    return IDLE
                records = get_scavenging_data(key)
                records.sort(key=get_sortable_date, reverse=True)
                return _scavenging_page(records, search_term, trigger, current_page, search_id)
            except Exception as e:  # broad by design: the page must answer even when a record cannot be rendered
                logger.error(f"Error updating scavenging results for {search_id}: {error_text(e)}")
                return dbc.Alert(f"Error al actualizar los resultados: {error_text(e)}", color="danger"), dash.no_update, dash.no_update

        @app.callback(
            Output(search_id, "value", allow_duplicate=True),
            Input(f"{search_id}-clear", "n_clicks"),
            prevent_initial_call=True,
        )
        def clear_scavenging_search(n_clicks):
            if n_clicks:
                return ""
            return dash.no_update


def _scavenging_page(records: list[dict[str, Any]] | None, search_term: str | None, triggered_id: Any, current_page: int | None, search_id: str) -> tuple[Any, Any, Any]:
    """What one subtab shows after a trigger: the page of rows, its pager and the page number."""
    if not records:
        return dbc.Alert("Sin datos.", color="info"), _pager(search_id, 1, 0), 1

    term = (search_term or "").strip()
    shown = _searched(records, term) if term else records
    total_pages = _total_pages(len(shown))
    page = _target_page(triggered_id, search_id, current_page, total_pages)
    page_items = shown[(page - 1) * MAX_ITEMS_PER_TAB : page * MAX_ITEMS_PER_TAB]

    body = create_scavenging_table(page_items, search_term=term)
    if term:
        body = html.Div([dbc.Alert(f"⛏️ {len(shown)} resultados para «{term}»", color="success", className="mb-3"), body])
    return body, _pager(search_id, page, len(shown)), page
