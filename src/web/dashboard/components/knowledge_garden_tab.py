import json
import re
from functools import partial
from html import unescape
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, State, dcc, html

# Import shared utilities
# Import repository pattern (NEW)
from src.exceptions.base import error_frames, error_text
from src.repositories import BaseRepository, CacheEntry
from src.services.data_loader import (
    KNOWLEDGE_SOURCES_CONFIG,
    SORTABLE_DATE_FIELDS,
    get_sortable_date,
    parse_date,
)
from src.services.data_loader import (
    format_article_date as format_article_date_shared,
)
from src.utils.logging import get_logger
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.shared.cache import TTLDataCache
from src.web.dashboard.components.shared.health import source_health_dots
from src.web.dashboard.components.shared.loading import loading_zone
from src.web.dashboard.components.shared.table import (
    create_refresh_button,
    paginate,
    pagination_controls,
    render_items_table,
    title_cell,
)
from src.web.dashboard.search_utils import (
    create_search_input,
    filter_content,
    highlight_segments,
)
from src.web.dashboard.source_names import source_name
from src.web.dashboard.utils import clicked_prop  # Trendshift (T-224): which period button was clicked

logger = get_logger(__name__)

# KNOWLEDGE GARDEN TAB - Reddit, dev communities, and similar sources
# KNOWLEDGE_SOURCES_CONFIG imported from data_loader


# NEW: Repository-based loading (SOLID Pattern)
def _kg_sort_key(article: dict) -> Any:
    """Sort key of a knowledge item: the date taken at load time when there is one."""
    return article["_kg_sort"] if "_kg_sort" in article else get_sortable_date(article)


# Stamp of a file that is not there (T-249). No real (modification time, size) pair equals it, so the empty answer
# cached under it ends the moment the file appears, as a loaded answer ends when its file is rewritten (T-197).
_NO_FILE_STAMP = (-1, -1)


def _display_source(item: dict[str, Any], fallback_name: str) -> Any:
    """What the garden shows as the source of ``item``: the name of its ``source`` when that is a key, else what it carries, else ``fallback_name``.

    Which name is right, per source:

    - The key of the source is the source. Lobsters, Dev.to and LessWrong write the key of their registry as the ``source``
      of every entry, and Open Source Projects the host of its site in a field of its model: the entry shows the name of
      the registry (``Lobsters``, ``Dev.to``, ``LessWrong``, ``Open Source Projects``), which is also what an entry of theirs
      that carried no ``source`` would show.
    - The file mixes several feeds, and its reader says which one gave the entry: the entry keeps what the reader wrote.
      Good Devs writes the host of the feed (and ``unknown`` when it could not read it), XTeink Firmware the name of the
      firmware (``Duet``, ``VCodex``, ``BookFusion Ink``), RSS Feeds ``RSS (<feed>)``, Substack ``Substack (<newsletter>)``,
      and each listing of «Impresión 3D» its site (``Printables``, ``MakerWorld``).
    - An entry that carries no ``source`` (HN Ask) shows the name of its source.

    A key no map names shows as it comes. The key is data and stays on the entry: the search of a subtab reads it as it
    is, and so does the line that tells a repository of Open Source Projects from one of Trendshift.
    """
    source = item.get("source", fallback_name)
    return source_name(source) if isinstance(source, str) else source


class KnowledgeGardenRepository(BaseRepository[list[dict[str, Any]]]):
    """Repository for one knowledge garden source.

    ``get()`` returns the items newest first, each of them a copy carrying
    ``_kg_sort`` (the sort date) and ``source_display_name``. They are computed
    once per cache period here: the Podcasts source alone holds thousands of
    items, and parsing a date per item on every render cost ~0.4 s (T-136).

    An optional source (``optional=True``, the ``optional`` key of its config
    entry) has no file until its ETL produces one. ``get()`` answers an empty
    list for it and logs one INFO line per cache period, where a missing file
    of any other source is an error (T-249). A file that exists but cannot be
    read is an error for both.
    """

    def __init__(self, data_path: str, source_name: str = "", optional: bool = False):
        """Initialize knowledge garden repository.

        Args:
            data_path: Path to knowledge data file
            source_name: Display source of an item that carries none
            optional: A missing file is empty, not an error (T-249)
        """
        super().__init__(
            data_path=Path(data_path),
            cache_ttl_seconds=3600,  # 1 hour cache
            enable_cache=True,
        )
        self.source_name = source_name
        self.optional = optional

    def get(self, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Read the source: the cached items, or the file.

        An optional source whose file is not there yet answers an empty list,
        cached like a loaded answer, so its line is written once per cache
        period and not on every render (T-249).

        Args:
            force_refresh: Force reload from source

        Returns:
            The items, newest first; empty for an optional source with no file yet

        Raises:
            RepositoryError: If the file exists and cannot be read, or if it is
                missing and the source is not optional
        """
        if not self.optional:
            return super().get(force_refresh)
        cached = self._cache
        if not force_refresh and cached is not None and self._is_cached():
            self._logger.debug(f"Cache hit for {self.data_path.name}")
            return cached.data
        if not self.data_path.exists():
            self._logger.info(f"{self.source_name or self.data_path.stem}: no file yet (optional source, the ETL has not produced it): {self.data_path}")
            self._cache = CacheEntry([], self.cache_ttl, _NO_FILE_STAMP)
            return []
        return super().get(force_refresh)  # the file is there: read it, and a failure is the error it always was

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        """Transform JSON data into knowledge items, newest first.

        Args:
            raw_data: Raw JSON data

        Returns:
            List of knowledge item dictionaries
        """
        if isinstance(raw_data, list):
            items: list[Any] = raw_data
        elif isinstance(raw_data, dict):
            # Handle cases where JSON might be a dict with a key containing the list
            if "articles" in raw_data and isinstance(raw_data["articles"], list):
                items = raw_data["articles"]
            elif "items" in raw_data and isinstance(raw_data["items"], list):
                items = raw_data["items"]
            # Single item
            elif all(k in raw_data for k in ["title", "url"]):
                items = [raw_data]
            else:
                items = []
        else:
            items = []
        fallback_name = self.source_name or self.data_path.stem
        enriched = [{**item, "_kg_sort": get_sortable_date(item), "source_display_name": _display_source(item, fallback_name)} for item in items if isinstance(item, dict)]
        enriched.sort(key=_kg_sort_key, reverse=True)
        return enriched


# One repository per configured source, keyed like KNOWLEDGE_SOURCES_CONFIG: a
# new source needs a config entry and a subtab, nothing else in this module.
# An entry with "optional": True makes its missing file empty instead of an error (T-249).
_repositories: dict[str, KnowledgeGardenRepository] = {key: KnowledgeGardenRepository(cfg["path"], cfg["name"], cfg.get("optional", False)) for key, cfg in KNOWLEDGE_SOURCES_CONFIG.items()}


# load_knowledge_from_file removed (unused/dead code)


def _load_all_knowledge_data(force_refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Read every configured source through its repository (newest first).

    Args:
        force_refresh: Bypass the repositories' one-hour cache too (Refresh).
    """
    data = {}
    for source_key, repo in _repositories.items():
        try:
            data[source_key] = repo.get(force_refresh=force_refresh) or []
        except Exception:
            # Gracefully handle missing/corrupt data files (e.g. ETL not yet run)
            data[source_key] = []
    return data


# Module cache via the shared TTL helper (spec 15 M2 — no NameError antipattern)
_knowledge_cache = TTLDataCache(ttl_seconds=60)


def get_all_knowledge_data(force_refresh: bool = False):
    """Load knowledge data from all configured sources (60s module cache).

    A forced refresh also bypasses the per-source repositories (1h cache);
    without that the Refresh button kept serving the same file for an hour.
    """
    loader = _load_all_knowledge_data
    if force_refresh:
        loader = partial(_load_all_knowledge_data, force_refresh=True)
    return _knowledge_cache.get(loader, force_refresh=force_refresh)


# --- Helper function to parse dates ---
# parse_date logic removed (using shared parse_date)


# --- Layout Generation ---

MAX_ARTICLES_PER_SOURCE = 50  # Limit number of articles displayed per source initially

# Single source of truth for the subtab list; search input IDs are derived
# from it so every subtab's search box is guaranteed to be wired. Typed
# explicitly: ``keys`` is a str or a list, and mypy would join both into
# ``object``.
# Podcasts left for the Feeds tab and Product Hunt for Shopping + Scavenging (2026-11-30, T-131 and T-132).
# T-152: the two listings of the "Impresión 3D" subtab, each with the file of each site.
# Reddit left on 2026-12-16 (T-260): «Reddit Tech» and «HypeURLs» are gone, and «Open Source» and «XTeink» keep their other source.
_STL_LISTS: dict[str, list[str]] = {"Populares": ["printables_popular", "makerworld_popular"], "Nuevos": ["printables_newest", "makerworld_newest"]}
KNOWLEDGE_TAB_DEFINITIONS: list[dict[str, Any]] = [
    {"label": "LessWrong", "keys": "lesswrong", "id": "lw"},
    {"label": "Good Devs", "keys": "gooddevs", "id": "gd"},
    {"label": "Lobsters", "keys": "lobsters", "id": "lobsters"},
    {"label": "HN Ask", "keys": "hackernews_ask", "id": "hn_ask"},
    # Developer community tab
    {"label": "Dev.to", "keys": "devto", "id": "devto"},
    {"label": "Open Source", "keys": "opensource", "id": "opensource"},
    {"label": "Substack", "keys": "substack", "id": "substack"},
    # T-224: "periods" maps each period button of the Trendshift subtab to its source; "keys" is the daily ranking,
    # the one on screen when the subtab opens.
    {"label": "Trendshift", "keys": "trendshift", "id": "trendshift", "periods": {"daily": "trendshift", "weekly": "trendshift_weekly", "monthly": "trendshift_monthly"}},
    {"label": "RSS Feeds", "keys": "rss_feeds", "id": "rss_feeds"},
    # T-133: the releases of Duet, VCodex and BookFusion Ink.
    {"label": "XTeink", "keys": "xteink_firmware", "id": "xteink"},
    # T-152: "lists" maps each button of the "Impresión 3D" subtab to its sources, one listing of each site
    # (Printables, MakerWorld); "keys" is the pair on screen when the subtab opens.
    {"label": "Impresión 3D", "keys": _STL_LISTS["Populares"], "id": "stl", "lists": _STL_LISTS},
]

# The subtab bar. Its active_tab is read by one dispatcher that marks the
# open subtab as activated; only that subtab's controller listens for it.
# With the bar as an input of every controller, each switch ran all twelve
# (T-136).
KG_TABS_ID = "knowledge-source-tabs-main"

# Star clicks. The stars are plain buttons, not callback inputs: Dash runs a
# pattern-matching callback once per button inserted into the page, so
# building a subtab's table sent fifty no-op star requests. Instead
# assets/js/kg_state.js flips the star, writes the request store, and the
# toggle callback persists the change and answers through the outcome
# element, which the script applies to every star showing that item.
KG_SAVE_REQUEST_ID = "kg-save-request"
KG_SAVE_OUTCOME_ID = "kg-save-outcome"

# The search filters on the server: wait for a pause in typing instead of a
# callback (and a whole page of rows) per keystroke.
KG_SEARCH_DEBOUNCE_MS = 400


def _knowledge_search_id(tab_def: dict) -> str:
    """Derive the search input ID for a tab definition (layout and callbacks agree)."""
    keys = tab_def["keys"]
    if isinstance(keys, str):
        return f"knowledge-search-{keys}"
    return f"knowledge-search-{'-'.join(keys)}"


def _knowledge_tab_id(tab_def: dict) -> str:
    """The subtab's id on the subtab bar (the value ``active_tab`` reports)."""
    return f"knowledge-tab-{tab_def['id']}"


# format_article_date removed (using shared logic)
def format_article_date(article):
    """Wrapper for shared formatting."""
    return format_article_date_shared(article)


# --- NUEVO badge plumbing (T-085) ---
# Rows/cards carry a machine-readable ISO date in data-kg-date so
# assets/js/kg_state.js can badge items newer than the previous visit
# (same UX as the Videos tab, spec 04 F5). Field order mirrors
# get_sortable_date so sort order and badges always agree.
_KG_DATE_FIELDS = SORTABLE_DATE_FIELDS  # one list, so the badge and the sort cannot drift apart (T-307)


def _kg_date_iso(article: dict) -> str:
    """Best-effort ISO 8601 timestamp for the client-side NUEVO badge (T-085).

    Parses the first date-ish field (same order as ``get_sortable_date``) and
    falls back to the raw string; ``assets/js/kg_state.js`` skips values that
    ``Date.parse`` rejects. Empty string for undated items — never badged.
    """
    raw = next((article.get(f) for f in _KG_DATE_FIELDS if article.get(f)), None)
    if not raw:
        return ""
    parsed = parse_date(raw)
    return parsed.isoformat() if parsed else str(raw)


def _tag_rows_with_kg_dates(table: Any, items: list[dict]) -> None:
    """Attach ``data-kg-date`` to each table body row, in item order (T-085).

    ``render_items_table`` builds plain ``html.Tr`` rows with no per-row
    attributes, and dbc components reject ``data-*`` wildcards — so the
    cleanest injection point is post-construction (Dash serializes data-*
    wildcards set this way; verified in Tests/unit/test_kg_new_badge.py).
    """
    for child in getattr(table, "children", None) or []:
        if isinstance(child, html.Tbody):
            # strict=False on purpose: badge tagging must never break rendering
            # if the shared table builder's structure ever changes.
            for row, article in zip(child.children or [], items, strict=False):
                setattr(row, "data-kg-date", _kg_date_iso(article))


# Same classes as the shared dbc star, so both look alike.
_KG_STAR_CLASS = "ms-1 p-0 border-0 btn btn-sm"


def _subtab_source_keys() -> set[str]:
    """The configured sources that have a subtab.

    A source can stay in ``KNOWLEDGE_SOURCES_CONFIG`` for the API after its subtab left for another tab
    (Podcasts, T-131): the global search and the health dots cover what the garden shows. A subtab with period
    buttons (Trendshift, T-224) reaches one more source per period, and one with list buttons ("Impresión 3D",
    T-152) one more pair per listing.
    """
    keys: set[str] = set()
    for tab_def in KNOWLEDGE_TAB_DEFINITIONS:
        keys.update([tab_def["keys"]] if isinstance(tab_def["keys"], str) else tab_def["keys"])
        keys.update(tab_def.get("periods", {}).values())
        for sources in tab_def.get("lists", {}).values():
            keys.update(sources)
    return keys


def _save_button(article: dict, request_store: str = KG_SAVE_REQUEST_ID, tab: str = "knowledge_garden") -> html.Button:
    """Star/unstar button for a knowledge item, flipped by ``kg_state.js``.

    A plain ``html.Button`` carrying the item hash in ``data-kg-hash`` and
    its state in ``data-kg-saved``; see ``KG_SAVE_REQUEST_ID`` for why it is
    not a callback input.

    Args:
        article: The item to star; it is registered for a later toggle.
        request_store: The store ``kg_state.js`` writes the click to. The
            Feeds tab names its own: its layout is never in the page with the
            garden's, which holds the default store.
        tab: The origin written on the saved record (see ``_SAVED_TAB_LABELS``).
    """
    h = saved_items.register_candidate(article, tab=tab)
    saved = saved_items.is_saved(h)
    star = html.Button(
        "★" if saved else "☆",
        className=f"{_KG_STAR_CLASS} {'btn-warning' if saved else 'btn-outline-secondary'}",
        title="Quitar de guardados" if saved else "Guardar para luego",
    )
    # Set after construction like the NUEVO dates above: Dash serializes
    # data-* wildcards added this way.
    setattr(star, "data-kg-hash", h)
    setattr(star, "data-kg-saved", "1" if saved else "0")
    if request_store != KG_SAVE_REQUEST_ID:
        setattr(star, "data-kg-store", request_store)
    return star


# Friendly labels for the saved-record "tab" field (T-053: News / Tech Radar /
# Markets now star into the same file). Old KG entries predate the field.
_SAVED_TAB_LABELS = {"knowledge_garden": "garden", "news": "news", "tech_radar": "radar", "markets": "markets", "feeds": "feeds", "skills_mcp": "skills & mcps"}


def _saved_tab_badge(tab: str | None) -> dbc.Badge:
    """Origin badge for a saved row (defaults to the garden for old records)."""
    label = _SAVED_TAB_LABELS.get(tab or "", tab or "garden")
    return dbc.Badge(label, color="secondary", pill=True, className="text-lowercase")


def _render_saved_subtab() -> html.Div:
    """Render the '⭐ Guardados' subtab content (read-it-later list)."""
    saved = saved_items.load_saved()
    container = html.Div(id="kg-saved-results")
    if not saved:
        container.children = dbc.Alert("Todavía no has guardado nada. Pulsa la estrella ☆ de cualquier item de la garden.", color="info")
        return container
    rows = [
        html.Tr(
            [
                html.Td(_save_button({"url": s.get("url"), "title": s.get("title"), "source": s.get("source")})),
                html.Td(html.A(s.get("title", ""), href=s.get("url"), target="_blank")),
                html.Td(_display_source(s, "")),
                html.Td(_saved_tab_badge(s.get("tab"))),
                html.Td(saved_items.saved_when(s.get("saved_at"))),
            ]
        )
        for s in saved
    ]
    table = dbc.Table(
        [html.Thead(html.Tr([html.Th(""), html.Th("Título"), html.Th("Fuente"), html.Th("Pestaña"), html.Th("Guardado")]))] + [html.Tbody(rows)],
        bordered=True,
        hover=True,
        striped=True,
        size="sm",
        color="dark",
    )
    container.children = html.Div(table, style={"maxHeight": "800px", "overflowY": "auto", "paddingRight": "15px"})
    return container


# Card-view toggle (spec 03 F2): available views and the label the toggle
# button shows while a given view is active (i.e. what a click switches TO).
KG_VIEWS = ("list", "cards")
KG_VIEW_TOGGLE_LABELS = {"list": "▦ Tarjetas", "cards": "☰ Lista"}

# Fields probed (first hit wins) for the card snippet text.
_KG_SNIPPET_FIELDS = ("summary", "description")

# HTML comments and tags. Reddit summaries arrive as the post's raw HTML
# (``<!-- SC_OFF --><div class="md"><p>…``), which the cards used to show as is.
# A tag starts with a letter, so "a < b" is left alone.
_HTML_COMMENT_OR_TAG = re.compile(r"<!--.*?-->|</?[A-Za-z][^>]*>", re.DOTALL)


def _plain_text(value: str) -> str:
    """Turn a snippet that carries HTML markup or entities into plain text."""
    if "<" not in value and "&" not in value:
        return value
    text = _HTML_COMMENT_OR_TAG.sub(" ", value) if "<" in value else value
    return re.sub(r"\s+", " ", unescape(text)).strip()


# --- Repository rows (T-134, T-204) ---
# A source that ranks repositories (Trendshift) carries numbers, and so does a
# record of opensourceprojects.dev once GitHub was asked about it. A row that
# has a star count (``stars``, or ``stars_count``) is a repository and gets a
# line with what it carries: rank, stars, trend figure, forks, language,
# topics. Under it comes the description; a record of opensourceprojects.dev
# gets that line before GitHub answered too, stars or not. Every other row
# renders as before.
# The lines carry no link: the title stays the first link of the row, where
# kg_state.js puts the NUEVO badge.
_KG_PERIOD_LABELS = {"daily": "hoy", "weekly": "esta semana", "monthly": "este mes", "yearly": "este año"}
_KG_LINE_MAX_CHARS = 200
_KG_TOPICS_SHOWN = 5
# Sources whose every item is a repository.
_KG_REPOSITORY_SOURCES = frozenset({"opensourceprojects.dev"})


def _is_count(value: Any) -> bool:
    """An integer that is not a boolean: what a count in a record looks like."""
    return isinstance(value, int) and not isinstance(value, bool)


def _n(value: int) -> str:
    """A count as a line of the table writes it: the thousands apart with a dot, as Spanish does."""
    return f"{value:,}".replace(",", ".")


def _count(article: dict, *names: str) -> int | None:
    """The first of the fields that holds a count; ``None`` when none does."""
    return next((article[name] for name in names if _is_count(article.get(name))), None)


def _is_repository(article: dict) -> bool:
    """Whether an item is a repository with figures: it carries a star count."""
    return _count(article, "stars", "stars_count") is not None


def _topics(article: dict) -> str:
    """The topics of a repository as one part of its line: the five first, an ellipsis when more came."""
    names = [str(topic).strip() for topic in article.get("topics") or [] if isinstance(topic, str) and topic.strip()]
    return ", ".join(names[:_KG_TOPICS_SHOWN]) + ("…" if len(names) > _KG_TOPICS_SHOWN else "")


def _repo_meta(article: dict) -> str:
    """``#1 · ★ 3.466 · +603 hoy · 116 forks · Rust``, with what the record has, in that order."""
    stars = _count(article, "stars", "stars_count")
    if stars is None:
        return ""
    parts: list[str] = []
    if _is_count(article.get("rank")):
        parts.append(f"#{article['rank']}")
    parts.append(f"★ {_n(stars)}")
    gained = _count(article, "stars_gained")
    if gained is not None:
        parts.append(f"+{_n(gained)} {_KG_PERIOD_LABELS.get(str(article.get('trend_period') or ''), 'en el periodo')}")
    forks = _count(article, "forks", "forks_count")
    if forks is not None:
        parts.append(f"{_n(forks)} forks")
    if article.get("language"):
        parts.append(str(article["language"]))
    topics = _topics(article)
    if topics:
        parts.append(topics)
    return " · ".join(parts)


def _muted_line(text: str, search_term: str = "") -> html.Div:
    """One small muted line: cut after 200 characters, highlighted when there is a search."""
    clipped = text[:_KG_LINE_MAX_CHARS] + ("…" if len(text) > _KG_LINE_MAX_CHARS else "")
    return html.Div(highlight_segments(clipped, search_term) if search_term else clipped, className="small text-muted")


def _description_line(article: dict, search_term: str = "") -> html.Div | None:
    """The description under a repository's title; ``None`` without one, or when it only repeats the title."""
    if not article.get("description"):
        return None
    text = _plain_text(str(article["description"]))
    title = next((str(article.get(field)) for field in ("title", "name", "full_name") if article.get(field)), "")
    if text.casefold() == _plain_text(title).casefold():
        return None
    return _muted_line(text, search_term)


def _knowledge_title_cell(article: dict, search_term: str) -> html.Div:
    """The Title cell of a list row: the linked title, then a repository's figures and description."""
    cell = title_cell(article, search_term, title_fields=("title", "name", "full_name"), url_fields=("url", "link", "html_url", "website"))
    if _is_repository(article) or article.get("source") in _KG_REPOSITORY_SOURCES:
        meta = _repo_meta(article)
        if meta:
            cell.children.append(_muted_line(meta))
        line = _description_line(article, search_term)
        if line is not None:
            cell.children.append(line)
    return cell


def _knowledge_card(article: dict, search_term: str = "") -> dbc.Col:
    """Build one minimalist result card (title, source, snippet, link + star).

    Mirrors the videos-tab card pattern (2-line clamped title, muted metadata)
    so both grids feel like the same design language.
    """
    title = next((str(article.get(f)) for f in ("title", "name", "full_name") if article.get(f)), "Sin título")
    url = next((article.get(f) for f in ("url", "link", "html_url", "website") if article.get(f)), None)
    snippet = next((_plain_text(str(article.get(f))) for f in _KG_SNIPPET_FIELDS if article.get(f)), "")
    meta = _repo_meta(article)

    title_children = highlight_segments(title, search_term) if search_term else title
    snippet_children = highlight_segments(snippet, search_term) if (search_term and snippet) else snippet

    header = html.Div(
        [
            _save_button(article),
            dbc.Badge(article.get("source_display_name", "Knowledge"), color="secondary", pill=True, className="ms-auto"),  # no text-lowercase: the name keeps its case
        ],
        className="d-flex align-items-center mb-1",
    )

    body = [
        header,
        html.H6(
            html.A(title_children, href=url, target="_blank", style={"color": "#A37FFF", "textDecoration": "none"}) if url else html.Span(title_children),
            className="card-title mb-1",
            style={"fontSize": "0.9rem", "overflow": "hidden", "textOverflow": "ellipsis", "display": "-webkit-box", "-webkitLineClamp": "2", "-webkitBoxOrient": "vertical", "minHeight": "2.5em"},
        ),
    ]
    if meta:
        body.append(html.P(meta, className="card-text text-muted mb-1", style={"fontSize": "0.75rem"}))
    if snippet:
        body.append(
            html.P(
                snippet_children,
                className="card-text text-muted mb-1",
                style={"fontSize": "0.8rem", "overflow": "hidden", "textOverflow": "ellipsis", "display": "-webkit-box", "-webkitLineClamp": "2", "-webkitBoxOrient": "vertical"},
            )
        )
    body.append(html.P(format_article_date(article), className="card-text text-muted mb-0", style={"fontSize": "0.75rem"}))

    # html.Div wrapper carries the data-* attribute (dbc components don't
    # accept wildcards); kg_state.js keys on it for the NUEVO badge (T-085).
    card_wrapper = html.Div(
        dbc.Card(dbc.CardBody(body), className="h-100"),
        className="h-100",
    )
    setattr(card_wrapper, "data-kg-date", _kg_date_iso(article))
    return dbc.Col(
        card_wrapper,
        xs=12,
        sm=6,
        md=4,
        className="mb-3",
    )


def _sorted_articles(source_keys) -> list[dict[str, Any]]:
    """Return the items of one or more sources, newest first."""
    if isinstance(source_keys, str):
        source_keys = [source_keys]
    all_knowledge_data = get_all_knowledge_data()
    articles: list[dict[str, Any]] = []
    for key in source_keys:
        articles.extend(all_knowledge_data.get(key, []))
    articles.sort(key=_kg_sort_key, reverse=True)
    return articles


def _knowledge_view(source_keys, search_term: str = "", display_name: str = "Knowledge", page: int = 1, view: str = "list") -> dict[str, Any]:
    """Build one page of a subtab: its content and what the pagination bar shows.

    Args:
        view: ``"list"`` renders the shared items table; ``"cards"`` renders
            the card grid (spec 03 F2 toggle).

    Returns:
        Dict with ``content`` (table, card grid or an alert), ``page`` (the
        clamped page actually rendered), ``showing``, ``total`` and
        ``total_pages`` of the filtered items.
    """
    all_articles_for_tab = _sorted_articles(source_keys)

    empty: dict[str, Any] = {"showing": 0, "total": 0, "total_pages": 0}
    if not all_articles_for_tab:
        return {**empty, "page": 1, "content": dbc.Alert(f"No hay datos de {display_name} todavía.", color="info")}

    if search_term:
        searchable_fields = ["title", "name", "full_name", "summary", "description", "source", "source_display_name"]
        all_articles_for_tab = filter_content(search_term, all_articles_for_tab, searchable_fields)

    if not all_articles_for_tab:
        return {**empty, "page": 1, "content": dbc.Alert(f"No hay nada de {display_name} que coincida con «{search_term}».", color="info")}

    page_items, total_pages, page = paginate(all_articles_for_tab, page, MAX_ARTICLES_PER_SOURCE)
    # The items come from a cache every subtab shares: they are tagged on copies.
    page_items = [article if "source_display_name" in article else {**article, "source_display_name": _display_source(article, display_name)} for article in page_items]
    built = {"page": page, "showing": len(page_items), "total": len(all_articles_for_tab), "total_pages": total_pages}
    found_alert = dbc.Alert(f"🌱 {len(all_articles_for_tab)} resultados para «{search_term}»", color="success", className="mb-3") if search_term else None

    if view == "cards":
        # Card grid (spec 03 F2): same page slice as the list, premium cards
        body = html.Div([_knowledge_card(article, search_term) for article in page_items], className="row")
    else:
        columns = [
            {
                "header": "",
                "cell": lambda article: _save_button(article),
                "td_kwargs": {"style": {"width": "2rem"}},
            },
            {
                "header": "Título",
                "cell": lambda article: _knowledge_title_cell(article, search_term),
            },
            {"header": "Fuente", "cell": lambda article: article.get("source_display_name", display_name)},
            # On one line: with a title column as wide as this one, "2026-11-28" broke over "04:33 UTC"
            {"header": "Fecha", "cell": lambda article: format_article_date(article), "td_kwargs": {"className": "text-nowrap"}},
        ]
        body = render_items_table(page_items, columns, empty_message=f"No hay nada de {display_name} que coincida con «{search_term}».", wrap_scroll=False)
        _tag_rows_with_kg_dates(body, page_items)  # data-kg-date for NUEVO badges (T-085)

    if found_alert:
        # The results container already scrolls; the summary stays above the rows.
        return {**built, "content": html.Div([found_alert, body])}
    return {**built, "content": html.Div(body, style={"maxHeight": "800px", "overflowY": "auto", "paddingRight": "15px"})}


def build_knowledge_table(source_keys, search_term: str = "", display_name: str = "Knowledge", page: int = 1, view: str = "list"):
    """Build the knowledge items list or card grid, filtered, highlighted and paginated.

    Returns:
        Tuple of (content, current_page): the page's table or card grid
        (without the pagination bar), and the clamped page actually rendered.
    """
    built = _knowledge_view(source_keys, search_term=search_term, display_name=display_name, page=page, view=view)
    return built["content"], built["page"]


def _page_info(built: dict[str, Any]) -> str:
    """Text of the pagination bar for a built page."""
    if not built["total"]:
        return "Sin elementos."
    return f"Mostrando {built['showing']} de {built['total']} · Página {built['page']} de {built['total_pages']}"


def _pending_dates(source_keys) -> html.Span:
    """Hidden list of a subtab's first-page dates, for the NUEVO counter.

    The table of a subtab that was not opened yet is not in the page, so
    kg_state.js cannot count its new items from rows. The list carries exactly
    the dates those rows would carry, in the same order, and is replaced
    together with the table.
    """
    dates = ",".join(date for date in (_kg_date_iso(article) for article in _sorted_articles(source_keys)[:MAX_ARTICLES_PER_SOURCE]) if date)
    placeholder = html.Span(hidden=True)
    setattr(placeholder, "data-kg-dates", dates)
    return placeholder


def create_knowledge_source_tab_content(source_keys, combined_name=None):
    """Search bar, pagination bar and an empty results container.

    The table itself is built by the controller when the subtab is first
    opened: building all of them up front sent ~600 KiB of layout and took
    half a second for the one subtab in view (T-136). Everything the
    controller takes as an input is rendered here, because Dash refuses to
    fire a callback whose input is not in the page. The results container
    carries the spinner of ``loading_zone`` (T-521), pinned to the window: it
    shows while the controller builds the table, and the line of the pager stays
    empty until then.
    """
    if isinstance(source_keys, str):
        source_keys = [source_keys]
        source_display_name = KNOWLEDGE_SOURCES_CONFIG[source_keys[0]]["name"]
    else:  # List of source keys (for combined tabs)
        source_display_name = combined_name or "Combined Knowledge"

    tab_search_id = f"knowledge-search-{'-'.join(source_keys)}"

    return html.Div(
        [
            dbc.Row(
                [
                    dbc.Col(
                        create_search_input(
                            input_id=tab_search_id,
                            placeholder=f"Buscar en {source_display_name}…",
                            clear_button=True,
                            debounce=KG_SEARCH_DEBOUNCE_MS,
                        ),
                        width=True,
                    ),
                    dbc.Col(
                        [
                            dbc.Button(
                                KG_VIEW_TOGGLE_LABELS["list"],
                                id=f"{tab_search_id}-view-toggle",
                                color="secondary",
                                size="sm",
                                className="float-end ms-2",
                                title="Alternar entre vista lista y tarjetas (spec 03 F2)",
                            ),
                            dbc.Button(
                                "🔄 Actualizar",
                                id=f"{tab_search_id}-refresh",
                                color="secondary",
                                size="sm",
                                className="float-end",
                            ),
                        ],
                        width="auto",
                    ),
                ],  # no bottom margin: the search box brings its own, and the pagination bar follows
            ),
            pagination_controls("kg", page=0, total_pages=0, showing=0, total=0, id_prefix=tab_search_id, info_id=f"{tab_search_id}-page-info", label=""),
            loading_zone(
                html.Div(
                    _pending_dates(source_keys),
                    id=f"{tab_search_id}-results",
                    style={"maxHeight": "860px", "overflowY": "auto", "paddingRight": "15px"},
                ),
                pinned=True,
            ),
            dcc.Store(id=f"{tab_search_id}-page"),  # empty until the table is first built
            dcc.Store(id=f"{tab_search_id}-view", data="list"),
            # Set to 1 by the dispatcher each time the subtab is opened: the controller builds the table then.
            dcc.Store(id=f"{tab_search_id}-activate", data=0),
        ]
    )


def _kg_activation(active_tab: str | None) -> tuple[Any, ...]:
    """Activation values for the subtab stores, in ``KNOWLEDGE_TAB_DEFINITIONS`` order.

    1 for the open subtab, ``no_update`` for the rest: only the store that
    changes triggers its controller. A subtab that is opened again gets the 1
    again and builds its table once more: the one it had was dropped when it
    was left (T-168).
    """
    return tuple(1 if _knowledge_tab_id(tab_def) == active_tab else dash.no_update for tab_def in KNOWLEDGE_TAB_DEFINITIONS)


def _kg_controller_plan(triggered_id, activated, current_page, current_view, search_id: str) -> tuple[int, str, bool] | None:
    """Decide what one subtab controller does: (page, view, force_refresh), or None.

    A subtab's table is built lazily, when the dispatcher first marks it as
    activated: until then its page store is empty and the controller stays
    idle. Afterwards only its own controls act, and opening another subtab
    does not reach this controller (T-136). Coming back builds it again where
    it was left: leaving a subtab drops its table from the page, since every
    Dash answer costs the renderer a pass over what is mounted (T-168).
    Refresh reloads it from disk.
    """
    if not current_page:
        return (1, "list", False) if activated else None
    page = int(current_page)
    view = current_view if current_view in KG_VIEWS else "list"
    if triggered_id == f"{search_id}-activate":
        return page, view, False  # opened again: the page and the view it was left in
    if triggered_id == f"{search_id}-prev":
        return page - 1, view, False
    if triggered_id == f"{search_id}-next":
        return page + 1, view, False
    if triggered_id == f"{search_id}-refresh":
        return page, view, True
    if triggered_id == f"{search_id}-view-toggle":
        return page, ("cards" if view == "list" else "list"), False
    # Trendshift (T-224): a click on another of its periods, from the first page and in the view on screen.
    if isinstance(triggered_id, str) and triggered_id.startswith(f"{search_id}-period-"):
        return 1, view, False
    if triggered_id == search_id:
        return 1, view, False  # a new search term restarts from the first page
    return None


def toggle_saved_item(request: Any) -> tuple[Any, Any]:
    """Apply a star click sent by ``kg_state.js``; answer with the state on disk.

    Returns the new content of the "⭐ Guardados" subtab and the outcome text
    (``n|hash|saved``) that the script applies to every star showing the
    item, which undoes its optimistic flip when the change did not stick.

    Args:
        request: ``{"hash": ..., "n": ...}`` as written to the request store.
    """
    if not isinstance(request, dict) or not request.get("hash"):
        return dash.no_update, dash.no_update
    h = request["hash"]
    try:
        # Unstar: the record lives in the saved file. First star: the item
        # comes from the render-time registry (the request only carries a
        # hash). An item the registry no longer knows (the server restarted
        # since the page was rendered) toggles nothing.
        record = saved_items.lookup_candidate(h)
        saved = saved_items.toggle_saved(record) if record is not None else saved_items.is_saved(h)
    except Exception as e:
        # The frames go into the line as text: a traceback prints the message too, which names the address a
        # failed request asked for (T-410).
        logger.error(f"Error toggling saved item {h}: {error_text(e)}\n{error_frames(e)}")
        saved = saved_items.is_saved(h)
    return _render_saved_subtab().children, f"{request.get('n')}|{h}|{int(saved)}"


# --- Trendshift: one source per period (T-224) ---
# The subtab has period buttons in front of its search box, one per ranking trendshift.io
# publishes a file for. They are inputs of its controller, so that controller is registered
# apart from the loop of ``register_knowledge_garden_callbacks``: Dash hands a callback its
# values by position, inputs first, and the other subtabs' controllers take no period.
# A click on the period on screen changes nothing: the rows stay. A click on another period
# rebuilds the table from that ranking's file, from its first page and in the view on screen.
# Every other control keeps the period, which a store holds and the controller reads as a state.
_KG_PERIOD_STORE = "-period"
_KG_PERIOD_BUTTON = "-period-"


def _kg_has_periods(tab_def: dict[str, Any]) -> bool:
    """Whether a subtab definition maps periods to source keys (its ``"periods"``)."""
    return bool(tab_def.get("periods"))


def _kg_period_label(period: str) -> str:
    """What a period button reads: the words of the figure line, capitalized ("Hoy", "Esta semana")."""
    return _KG_PERIOD_LABELS.get(period, period).capitalize()


def _kg_period_buttons(tab_def: dict[str, Any]) -> dbc.ButtonGroup | None:
    """The period buttons of a subtab that has periods, the first one filled; ``None`` for every other subtab.

    A button's id ends in ``-period-<period>``: the controller reads the period off the id of the button that fired.
    """
    periods: dict[str, str] = tab_def.get("periods") or {}
    if not periods:
        return None
    prefix = f"{_knowledge_search_id(tab_def)}{_KG_PERIOD_BUTTON}"
    return dbc.ButtonGroup(
        [dbc.Button(_kg_period_label(period), id=f"{prefix}{period}", color="primary" if index == 0 else "secondary", size="sm", n_clicks=0) for index, period in enumerate(periods)], size="sm"
    )


def _kg_add_period_selector(content: html.Div, tab_def: dict[str, Any]) -> None:
    """Give a subtab that has periods its period buttons and the store that holds the period on screen.

    Does nothing for every other subtab. ``content`` is what ``create_knowledge_source_tab_content`` returned.
    """
    buttons = _kg_period_buttons(tab_def)
    if buttons is None:
        return
    (toolbar,) = [child for child in content.children if isinstance(child, dbc.Row)]
    # On its own row below ``md``, where the search box needs the whole width.
    toolbar.children.insert(0, dbc.Col(buttons, xs=12, md="auto", className="mb-2 mb-md-0"))
    content.children.append(dcc.Store(id=f"{_knowledge_search_id(tab_def)}{_KG_PERIOD_STORE}", data=next(iter(tab_def["periods"]))))


def _kg_period_of(component_id: Any, search_id: str) -> str | None:
    """The period a component id names when it is one of the subtab's period buttons; ``None`` for anything else."""
    if not isinstance(component_id, str):
        return None
    prefix = f"{search_id}{_KG_PERIOD_BUTTON}"
    return component_id.removeprefix(prefix) if component_id.startswith(prefix) else None


def _register_period_subtab_callbacks(app, tab_def: dict[str, Any]) -> None:
    """The controller and the clear button of a subtab that has period buttons (Trendshift, T-224).

    The controller has the outputs and the decisions of the one the loop of
    ``register_knowledge_garden_callbacks`` gives every other subtab, and one output more
    per button and one for the store: the period on screen.
    """
    search_id = _knowledge_search_id(tab_def)
    label = tab_def["label"]
    periods: dict[str, str] = tab_def["periods"]
    buttons = [f"{search_id}{_KG_PERIOD_BUTTON}{period}" for period in periods]
    store = f"{search_id}{_KG_PERIOD_STORE}"
    idle = (dash.no_update,) * (8 + len(buttons))

    @app.callback(
        [
            Output(f"{search_id}-results", "children"),
            Output(f"{search_id}-page", "data"),
            Output(f"{search_id}-view", "data"),
            Output(f"{search_id}-view-toggle", "children"),
            Output(f"{search_id}-page-info", "children"),
            Output(f"{search_id}-prev", "disabled"),
            Output(f"{search_id}-next", "disabled"),
            # The period on screen: the store every other control reads it from, and the fill of each button.
            Output(store, "data"),
            *[Output(button, "color") for button in buttons],
        ],
        [
            Input(search_id, "value"),
            Input(f"{search_id}-prev", "n_clicks"),
            Input(f"{search_id}-next", "n_clicks"),
            Input(f"{search_id}-refresh", "n_clicks"),
            Input(f"{search_id}-view-toggle", "n_clicks"),
            Input(f"{search_id}-activate", "data"),
            *[Input(button, "n_clicks") for button in buttons],
        ],
        [State(f"{search_id}-page", "data"), State(f"{search_id}-view", "data"), State(store, "data")],
        prevent_initial_call=True,
    )
    def update_period_controller(search_term, _prev, _next, _refresh, _view_toggle, activated, *clicked_then_state, label=label, periods=periods, search_id=search_id, idle=idle):
        current_page, current_view, period = clicked_then_state[-3:]
        try:
            on_screen = period if period in periods else next(iter(periods))
            clicked = _kg_period_of(dash.ctx.triggered_id, search_id)
            if clicked and clicked_prop() is None:
                return idle  # a period button Dash inserted or rendered again, not one anybody clicked
            if clicked and clicked == on_screen:
                return idle  # the period on screen was clicked again: the rows are the right ones already
            if clicked and clicked not in periods:
                return idle  # not one of its buttons: a page kept open from before the list of periods changed
            plan = _kg_controller_plan(dash.ctx.triggered_id, activated, current_page, current_view, search_id)
            if plan is None:
                return idle
            page, view, force_refresh = plan
            if force_refresh:
                get_all_knowledge_data(force_refresh=True)
            on_screen = clicked or on_screen
            source = periods[on_screen]
            built = _knowledge_view(source, search_term=(search_term or "").strip(), display_name=KNOWLEDGE_SOURCES_CONFIG[source]["name"], page=page, view=view)
            return (
                built["content"],
                built["page"],
                view,
                KG_VIEW_TOGGLE_LABELS[view],
                _page_info(built),
                built["page"] <= 1,
                built["page"] >= built["total_pages"],
                on_screen,
                *("primary" if name == on_screen else "secondary" for name in periods),
            )
        except Exception as e:
            logger.error(f"Error in knowledge controller for {label}: {error_text(e)}")
            return dbc.Alert(f"Error al buscar: {error_text(e)}", color="danger"), 1, dash.no_update, dash.no_update, dash.no_update, True, True, *idle[7:]

    @app.callback(
        Output(search_id, "value", allow_duplicate=True),
        Input(f"{search_id}-clear", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_period_subtab_search(n_clicks):
        """The clear button of the search box, as every other subtab has it."""
        return "" if n_clicks else dash.no_update


# --- Impresión 3D: one pair of sources per listing (T-152) ---
# The subtab has two buttons in front of its search box, «Populares» and «Nuevos», and each shows one listing of
# each site (Printables, MakerWorld) as one table. The mechanism is that of the period buttons above: the buttons
# are inputs of a controller registered apart from the loop of ``register_knowledge_garden_callbacks``, the listing
# on screen lives in a store, a click on the other button rebuilds the table from that listing's files, and every
# other control keeps the listing. What differs is the row: a model carries the counts the site publishes, its
# author and the day the site published it, and every text of the subtab is Spanish.
_KG_LIST_STORE = "-list"
_KG_LIST_BUTTON = "-list-"

# What the search box of the subtab reads: the title, the summary, the site, the author and the tags.
_KG_STL_SEARCH_FIELDS = ("title", "summary", "source", "source_display_name", "author", "author_handle", "tags")
# The counts of a model and how the line names them, in the order it shows them.
_KG_STL_COUNTS = (("likes_count", "me gusta"), ("makes_count", "impresiones"), ("downloads_count", "descargas"), ("remixes_count", "remixes"), ("collections_count", "colecciones"))


def _kg_has_lists(tab_def: dict[str, Any]) -> bool:
    """Whether a subtab definition maps list buttons to source keys (its ``"lists"``)."""
    return bool(tab_def.get("lists"))


def _kg_list_buttons(tab_def: dict[str, Any]) -> dbc.ButtonGroup | None:
    """The list buttons of a subtab that has lists, the first one filled; ``None`` for every other subtab.

    A button's id ends in ``-list-<name>``, with the caption of the button as ``name``: the controller reads the
    listing off the id of the button that fired.
    """
    lists: dict[str, Any] = tab_def.get("lists") or {}
    if not lists:
        return None
    prefix = f"{_knowledge_search_id(tab_def)}{_KG_LIST_BUTTON}"
    return dbc.ButtonGroup([dbc.Button(name, id=f"{prefix}{name}", color="primary" if index == 0 else "secondary", size="sm", n_clicks=0) for index, name in enumerate(lists)], size="sm")


def _kg_find(component: Any, component_id: str) -> Any | None:
    """The first component of a built tree that carries ``component_id``; ``None`` when there is none."""
    if component is None:
        return None
    if getattr(component, "id", None) == component_id:
        return component
    children = getattr(component, "children", None)
    if children is None:
        return None
    for child in children if isinstance(children, (list, tuple)) else [children]:
        found = _kg_find(child, component_id)
        if found is not None:
            return found
    return None


def _kg_add_list_selector(content: html.Div, tab_def: dict[str, Any]) -> None:
    """Give a subtab that has lists its buttons, the store of the listing on screen and its texts in Spanish.

    Does nothing for every other subtab. ``content`` is what ``create_knowledge_source_tab_content`` returned: its
    search box and its Refresh button come with English texts, which are replaced here for this subtab only.
    """
    buttons = _kg_list_buttons(tab_def)
    if buttons is None:
        return
    search_id = _knowledge_search_id(tab_def)
    (toolbar,) = [child for child in content.children if isinstance(child, dbc.Row)]
    # On its own row below ``md``, where the search box needs the whole width.
    toolbar.children.insert(0, dbc.Col(buttons, xs=12, md="auto", className="mb-2 mb-md-0"))
    box = _kg_find(toolbar, search_id)
    if box is not None:
        box.placeholder = f"Buscar en {tab_def['label']}…"
    refresh = _kg_find(toolbar, f"{search_id}-refresh")
    if refresh is not None:
        refresh.children = "🔄 Actualizar"
    content.children.append(dcc.Store(id=f"{search_id}{_KG_LIST_STORE}", data=next(iter(tab_def["lists"]))))


def _kg_stl_meta(article: dict[str, Any]) -> str:
    """``#1 · 62,892 me gusta · 2,548 impresiones · …``: the rank of the model and the counts the site publishes, with what the record has, in that order."""
    parts: list[str] = []
    if _is_count(article.get("rank")):
        parts.append(f"#{article['rank']}")
    for field, label in _KG_STL_COUNTS:
        value = _count(article, field)
        if value is not None:
            parts.append(f"{value:,} {label}")
    return " · ".join(parts)


def _kg_stl_by_line(article: dict[str, Any]) -> str:
    """``de RostaP · publicado el 2023-08-12``: the author and the day the site published the model, with what the record has."""
    parts: list[str] = []
    author = str(article.get("author") or "").strip()
    if author:
        parts.append(f"de {author}")
    published = parse_date(article.get("model_published_at")) if article.get("model_published_at") else None
    if published:
        parts.append(f"publicado el {published:%Y-%m-%d}")
    return " · ".join(parts)


def _kg_stl_title_cell(article: dict[str, Any], search_term: str) -> html.Div:
    """The Title cell of a row: the linked title, then the counts, the author and the day, and the summary."""
    cell = title_cell(article, search_term, title_fields=("title",), url_fields=("url",))
    meta = _kg_stl_meta(article)
    if meta:
        cell.children.append(_muted_line(meta))
    by = _kg_stl_by_line(article)
    if by:
        cell.children.append(_muted_line(by))
    if article.get("summary"):
        cell.children.append(_muted_line(str(article["summary"]), search_term))
    return cell


def _kg_stl_card(article: dict[str, Any], search_term: str = "") -> dbc.Col:
    """One card of the grid view: the star, the site, the linked title, the counts, the author and the day, the summary, the date.

    Built like ``_knowledge_card``, which shows a repository's figures and would leave a model's out.
    """
    title = str(article.get("title") or "Sin título")
    url = article.get("url")
    site = article.get("source_display_name") or _display_source(article, "") or ""
    meta, by = _kg_stl_meta(article), _kg_stl_by_line(article)
    snippet = _plain_text(str(article.get("summary") or ""))
    title_children = highlight_segments(title, search_term) if search_term else title
    snippet_children = highlight_segments(snippet, search_term) if (search_term and snippet) else snippet
    small = {"fontSize": "0.75rem"}
    clamp = {"overflow": "hidden", "textOverflow": "ellipsis", "display": "-webkit-box", "-webkitLineClamp": "2", "-webkitBoxOrient": "vertical"}
    body: list[Any] = [
        html.Div([_save_button(article), dbc.Badge(site, color="secondary", pill=True, className="ms-auto")], className="d-flex align-items-center mb-1"),
        html.H6(
            html.A(title_children, href=url, target="_blank", style={"color": "#A37FFF", "textDecoration": "none"}) if url else html.Span(title_children),
            className="card-title mb-1",
            style={"fontSize": "0.9rem", "minHeight": "2.5em", **clamp},
        ),
    ]
    if meta:
        body.append(html.P(meta, className="card-text text-muted mb-1", style=small))
    if by:
        body.append(html.P(by, className="card-text text-muted mb-1", style=small))
    if snippet:
        body.append(html.P(snippet_children, className="card-text text-muted mb-1", style={"fontSize": "0.8rem", **clamp}))
    body.append(html.P(format_article_date(article), className="card-text text-muted mb-0", style=small))
    # html.Div wrapper carries the data-* attribute (dbc components don't accept wildcards); kg_state.js keys on it
    # for the NUEVO badge (T-085).
    wrapper = html.Div(dbc.Card(dbc.CardBody(body), className="h-100"), className="h-100")
    setattr(wrapper, "data-kg-date", _kg_date_iso(article))
    return dbc.Col(wrapper, xs=12, sm=6, md=4, className="mb-3")


def _kg_stl_view(source_keys: list[str], search_term: str = "", page: int = 1, view: str = "list") -> dict[str, Any]:
    """Build one page of the "Impresión 3D" subtab: its content and what the pagination bar shows.

    As ``_knowledge_view`` does for the other subtabs (the items newest first, the first sighting being the date,
    so a newcomer to a listing floats up), with the texts in Spanish and a search that reads the author and the
    tags too.

    Args:
        view: ``"list"`` renders the table; ``"cards"`` renders the card grid.

    Returns:
        Dict with ``content`` (table, card grid or an alert), ``page`` (the clamped page actually rendered),
        ``showing``, ``total`` and ``total_pages`` of the filtered items.
    """
    articles = _sorted_articles(source_keys)
    empty: dict[str, Any] = {"showing": 0, "total": 0, "total_pages": 0}
    if not articles:
        return {**empty, "page": 1, "content": dbc.Alert("Sin datos.", color="info")}
    if search_term:
        articles = filter_content(search_term, articles, list(_KG_STL_SEARCH_FIELDS))
    if not articles:
        return {**empty, "page": 1, "content": dbc.Alert(f"Sin resultados para «{search_term}».", color="info")}
    page_items, total_pages, page = paginate(articles, page, MAX_ARTICLES_PER_SOURCE)
    built = {"page": page, "showing": len(page_items), "total": len(articles), "total_pages": total_pages}
    if view == "cards":
        body = html.Div([_kg_stl_card(article, search_term) for article in page_items], className="row")
    else:
        columns = [
            {"header": "", "cell": lambda article: _save_button(article), "td_kwargs": {"style": {"width": "2rem"}}},
            {"header": "Título", "cell": lambda article: _kg_stl_title_cell(article, search_term)},
            {"header": "Sitio", "cell": lambda article: article.get("source_display_name") or _display_source(article, "") or ""},
            # On one line: the date broke over "04:33 UTC" in a column as narrow as this one.
            {"header": "Fecha", "cell": lambda article: format_article_date(article), "td_kwargs": {"className": "text-nowrap"}},
        ]
        body = render_items_table(page_items, columns, empty_message="Sin datos.", wrap_scroll=False)
        _tag_rows_with_kg_dates(body, page_items)  # data-kg-date for NUEVO badges (T-085)
    if search_term:
        # The results container already scrolls; the summary stays above the rows.
        noun = "resultado" if built["total"] == 1 else "resultados"
        return {**built, "content": html.Div([dbc.Alert(f"🌱 {built['total']} {noun} para «{search_term}»", color="success", className="mb-3"), body])}
    return {**built, "content": html.Div(body, style={"maxHeight": "800px", "overflowY": "auto", "paddingRight": "15px"})}


def _kg_stl_page_info(built: dict[str, Any]) -> str:
    """Text of the pagination bar for a built page: the one of every subtab of the garden, «Mostrando N de M · Página X de Y»."""
    if not built["total"]:
        return "Sin datos."
    return _page_info(built)


def _kg_list_of(component_id: Any, search_id: str) -> str | None:
    """The listing a component id names when it is one of the subtab's list buttons; ``None`` for anything else."""
    if not isinstance(component_id, str):
        return None
    prefix = f"{search_id}{_KG_LIST_BUTTON}"
    return component_id.removeprefix(prefix) if component_id.startswith(prefix) else None


def _register_list_subtab_callbacks(app, tab_def: dict[str, Any]) -> None:
    """The controller and the clear button of a subtab that has list buttons ("Impresión 3D", T-152).

    The controller has the outputs and the decisions of the one the loop of
    ``register_knowledge_garden_callbacks`` gives every other subtab, and one output more
    per button and one for the store: the listing on screen.
    """
    search_id = _knowledge_search_id(tab_def)
    label = tab_def["label"]
    lists: dict[str, list[str]] = tab_def["lists"]
    buttons = [f"{search_id}{_KG_LIST_BUTTON}{name}" for name in lists]
    store = f"{search_id}{_KG_LIST_STORE}"
    idle = (dash.no_update,) * (8 + len(buttons))

    @app.callback(
        [
            Output(f"{search_id}-results", "children"),
            Output(f"{search_id}-page", "data"),
            Output(f"{search_id}-view", "data"),
            Output(f"{search_id}-view-toggle", "children"),
            Output(f"{search_id}-page-info", "children"),
            Output(f"{search_id}-prev", "disabled"),
            Output(f"{search_id}-next", "disabled"),
            # The listing on screen: the store every other control reads it from, and the fill of each button.
            Output(store, "data"),
            *[Output(button, "color") for button in buttons],
        ],
        [
            Input(search_id, "value"),
            Input(f"{search_id}-prev", "n_clicks"),
            Input(f"{search_id}-next", "n_clicks"),
            Input(f"{search_id}-refresh", "n_clicks"),
            Input(f"{search_id}-view-toggle", "n_clicks"),
            Input(f"{search_id}-activate", "data"),
            *[Input(button, "n_clicks") for button in buttons],
        ],
        [State(f"{search_id}-page", "data"), State(f"{search_id}-view", "data"), State(store, "data")],
        prevent_initial_call=True,
    )
    def update_list_controller(search_term, _prev, _next, _refresh, _view_toggle, activated, *clicked_then_state, label=label, lists=lists, search_id=search_id, idle=idle):
        current_page, current_view, on_screen = clicked_then_state[-3:]
        try:
            on_screen = on_screen if on_screen in lists else next(iter(lists))
            view = current_view if current_view in KG_VIEWS else "list"
            clicked = _kg_list_of(dash.ctx.triggered_id, search_id)
            if clicked:
                if clicked_prop() is None or clicked == on_screen or clicked not in lists:
                    return idle  # a button Dash inserted or rendered again, the listing on screen, or one of a page kept open from before the lists changed
                page, force_refresh = 1, False  # the other listing, from its first page and in the view on screen
            else:
                plan = _kg_controller_plan(dash.ctx.triggered_id, activated, current_page, current_view, search_id)
                if plan is None:
                    return idle
                page, view, force_refresh = plan
            if force_refresh:
                get_all_knowledge_data(force_refresh=True)
            on_screen = clicked or on_screen
            built = _kg_stl_view(lists[on_screen], search_term=(search_term or "").strip(), page=page, view=view)
            return (
                built["content"],
                built["page"],
                view,
                KG_VIEW_TOGGLE_LABELS[view],
                _kg_stl_page_info(built),
                built["page"] <= 1,
                built["page"] >= built["total_pages"],
                on_screen,
                *("primary" if name == on_screen else "secondary" for name in lists),
            )
        except Exception as e:
            logger.error(f"Error in knowledge controller for {label}: {error_text(e)}")
            return dbc.Alert(f"Error al buscar: {error_text(e)}", color="danger"), 1, dash.no_update, dash.no_update, dash.no_update, True, True, *idle[7:]

    @app.callback(
        Output(search_id, "value", allow_duplicate=True),
        Input(f"{search_id}-clear", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_list_subtab_search(n_clicks):
        """The clear button of the search box, as every other subtab has it."""
        return "" if n_clicks else dash.no_update


def register_knowledge_garden_callbacks(app):
    """Register the subtab controllers, the dispatcher that activates a subtab and the star toggle.

    Every subtab's search bar and pagination bar are rendered eagerly, so the
    literal component ids used here as inputs are in the layout before the
    table exists; Dash refuses to fire a callback whose input is not in the
    page.
    """
    idle = (dash.no_update,) * 7
    for tab_def in KNOWLEDGE_TAB_DEFINITIONS:
        search_id = _knowledge_search_id(tab_def)
        keys = tab_def["keys"]
        label = tab_def["label"]

        # Trendshift (T-224): a subtab with period buttons gets its controller, which takes them as inputs, and its clear button from there.
        if _kg_has_periods(tab_def):
            _register_period_subtab_callbacks(app, tab_def)
            continue

        # "Impresión 3D" (T-152): a subtab with list buttons gets its controller, which takes them as inputs, and its clear button from there.
        if _kg_has_lists(tab_def):
            _register_list_subtab_callbacks(app, tab_def)
            continue

        @app.callback(
            [
                Output(f"{search_id}-results", "children"),
                Output(f"{search_id}-page", "data"),
                Output(f"{search_id}-view", "data"),
                Output(f"{search_id}-view-toggle", "children"),
                Output(f"{search_id}-page-info", "children"),
                Output(f"{search_id}-prev", "disabled"),
                Output(f"{search_id}-next", "disabled"),
            ],
            [
                Input(search_id, "value"),
                Input(f"{search_id}-prev", "n_clicks"),
                Input(f"{search_id}-next", "n_clicks"),
                Input(f"{search_id}-refresh", "n_clicks"),
                Input(f"{search_id}-view-toggle", "n_clicks"),
                Input(f"{search_id}-activate", "data"),
            ],
            [State(f"{search_id}-page", "data"), State(f"{search_id}-view", "data")],
            # Idle on insertion: the table is built when the dispatcher
            # writes the activate store, not when the subtab bar appears.
            prevent_initial_call=True,
        )
        def update_knowledge_controller(search_term, _prev, _next, _refresh, _view_toggle, activated, current_page, current_view, keys=keys, label=label, search_id=search_id, idle=idle):
            try:
                plan = _kg_controller_plan(dash.ctx.triggered_id, activated, current_page, current_view, search_id)
                if plan is None:
                    return idle
                page, view, force_refresh = plan
                if force_refresh:
                    get_all_knowledge_data(force_refresh=True)
                built = _knowledge_view(keys, search_term=(search_term or "").strip(), display_name=label, page=page, view=view)
                return built["content"], built["page"], view, KG_VIEW_TOGGLE_LABELS[view], _page_info(built), built["page"] <= 1, built["page"] >= built["total_pages"]
            except Exception as e:
                logger.error(f"Error in knowledge controller for {label}: {error_text(e)}")
                return dbc.Alert(f"Error al buscar: {error_text(e)}", color="danger"), 1, dash.no_update, dash.no_update, dash.no_update, True, True

        @app.callback(
            Output(search_id, "value", allow_duplicate=True),
            Input(f"{search_id}-clear", "n_clicks"),
            prevent_initial_call=True,
        )
        def clear_knowledge_search(n_clicks):
            if n_clicks:
                return ""
            return dash.no_update

    # One callback listens to the subtab bar and marks the open subtab as
    # activated; only that subtab's controller runs.
    @app.callback(
        [Output(f"{_knowledge_search_id(tab_def)}-activate", "data") for tab_def in KNOWLEDGE_TAB_DEFINITIONS],
        Input(KG_TABS_ID, "active_tab"),
        # Runs on insertion too, to activate the subtab that is open when the
        # tab first renders.
        prevent_initial_call=False,
    )
    def dispatch_kg_activation(active_tab):
        return _kg_activation(active_tab)

    # Leaving a subtab drops its table from the page (T-168). Every Dash answer costs the renderer a pass over the
    # components mounted, and the tables of the subtabs left behind made the twelfth one answer in 256 ms where the
    # first took 93 (measured locally with copies of the production files): one table on the page at a time keeps
    # the cost of the first. A subtab opened again is rebuilt by its controller, at the page and view it was left
    # in (its stores stay). Clientside, so it costs no request; idle on insertion, when there is nothing to drop.
    app.clientside_callback(
        f"""
        function(activeTab) {{
            var tabIds = {json.dumps([_knowledge_tab_id(tab_def) for tab_def in KNOWLEDGE_TAB_DEFINITIONS])};
            return tabIds.map(function(tabId) {{
                return tabId === activeTab ? window.dash_clientside.no_update : [];
            }});
        }}
        """,
        [Output(f"{_knowledge_search_id(tab_def)}-results", "children", allow_duplicate=True) for tab_def in KNOWLEDGE_TAB_DEFINITIONS],
        Input(KG_TABS_ID, "active_tab"),
        prevent_initial_call=True,
    )

    # Save/unsave toggle (spec 03 F3): one callback for every star of the tab
    @app.callback(
        [Output("kg-saved-results", "children"), Output(KG_SAVE_OUTCOME_ID, "children")],
        Input(KG_SAVE_REQUEST_ID, "data"),
        prevent_initial_call=True,
    )
    def toggle_saved_item_callback(request):
        return toggle_saved_item(request)

    # Garden global search across every source (spec 03 F1)
    @app.callback(
        Output("kg-global-results", "children"),
        Input("kg-global-search-input", "value"),
        prevent_initial_call=True,
    )
    def kg_global_search(search_term):
        """Search every knowledge source and group results by source."""
        try:
            term = (search_term or "").strip()
            if not term:
                return dbc.Alert("Escribe un término para comenzar.", color="secondary")

            all_data = get_all_knowledge_data()
            searchable_fields = ["title", "name", "full_name", "summary", "description", "source"]
            shown = _subtab_source_keys()

            groups = []
            total = 0
            for key, articles in all_data.items():
                if not articles or key not in shown:
                    continue
                source_name = KNOWLEDGE_SOURCES_CONFIG.get(key, {}).get("name", key)
                candidates = [dict(a) for a in articles]
                matches = filter_content(term, candidates, searchable_fields)
                if matches:
                    matches.sort(key=get_sortable_date, reverse=True)
                    groups.append((source_name, matches))
                    total += len(matches)

            if not groups:
                return dbc.Alert(f"Sin resultados para '{term}' en la garden.", color="info")

            groups.sort(key=lambda g: len(g[1]), reverse=True)
            summary = dbc.Alert(
                f"🌱 {total} resultados en {len(groups)} fuentes para '{term}'",
                color="success",
                className="mb-3",
            )

            sections = [summary]
            for source_name, matches in groups[:12]:
                sections.append(
                    html.Div(
                        [
                            html.H6(
                                [
                                    f"{source_name} ",
                                    dbc.Badge(len(matches), color="secondary", pill=True),
                                ],
                                className="mt-3 mb-1",
                            ),
                            render_items_table(
                                matches[:15],
                                [
                                    {"header": "Título", "cell": lambda a: _knowledge_title_cell(a, term)},
                                    {"header": "Fecha", "cell": lambda a: format_article_date(a)},
                                ],
                                empty_message="Sin resultados.",
                                wrap_scroll=False,
                            ),
                        ]
                    )
                )
            return html.Div(sections)
        except Exception as e:
            logger.error(f"Error in KG global search: {error_text(e)}")
            return dbc.Alert(f"Error en la búsqueda global: {error_text(e)}", color="danger")


# Main function to render the knowledge garden tab
def render_knowledge_garden_tab():
    """Render the complete knowledge garden tab with all sub-tabs."""
    tab_definitions = KNOWLEDGE_TAB_DEFINITIONS

    tabs_children = [
        dbc.Tab(
            label="⭐ Guardados",
            tab_id="knowledge-tab-saved",
            children=_render_saved_subtab(),
            id="knowledge-tab-saved-container",
        )
    ]

    # 2. Standard Knowledge Sources (Table Layout)
    for tab_def in tab_definitions:
        tab_id = _knowledge_tab_id(tab_def)
        content = create_knowledge_source_tab_content(tab_def["keys"], combined_name=tab_def["label"])
        _kg_add_period_selector(content, tab_def)  # Trendshift (T-224): its period buttons and store; nothing for any other subtab
        _kg_add_list_selector(content, tab_def)  # "Impresión 3D" (T-152): its list buttons, store and Spanish toolbar; nothing for any other subtab
        tabs_children.append(
            dbc.Tab(
                label=tab_def["label"],
                tab_id=tab_id,
                children=content,
                id=tab_id + "-container",
            )
        )

    # Health dots for every source the garden shows (spec 03 F4)
    shown = _subtab_source_keys()
    health_sources = {cfg["name"]: cfg.get("path", "") for key, cfg in KNOWLEDGE_SOURCES_CONFIG.items() if cfg.get("path") and key in shown}

    return html.Div(
        [
            html.H3(
                [
                    "Knowledge Garden ",
                    # Filled client-side by assets/js/kg_state.js (T-085):
                    # "N NUEVO" chip counting items newer than the last visit.
                    html.Span(
                        "",
                        id="kg-new-counter",
                        className="ms-2 align-middle",
                        style={"fontSize": "0.8rem", "verticalAlign": "middle"},
                    ),
                ],
                className="mb-3",
            ),
            source_health_dots(health_sources, title="Salud de fuentes:"),
            # Garden global search — one query across every source (spec 03 F1). dbc.Input is the <input> itself: dcc.Input
            # puts the class on a wrapper and leaves a 211 px box inside it, which cut the placeholder (T-289)
            dbc.Input(
                id="kg-global-search-input",
                type="text",
                placeholder="🔎 Buscar en todas las fuentes de la garden… (ej. kubernetes rust)",
                debounce=True,
                className="mb-2",
            ),
            html.Div(
                dbc.Alert("Escribe un término para buscar en todas las fuentes a la vez; los resultados se agrupan por fuente.", color="secondary"),
                id="kg-global-results",
                className="mb-3",
            ),
            # Star clicks: written by assets/js/kg_state.js, answered below.
            dcc.Store(id=KG_SAVE_REQUEST_ID),
            html.Span(id=KG_SAVE_OUTCOME_ID, hidden=True, className="wt-save-outcome"),
            dbc.Tabs(
                id=KG_TABS_ID,
                children=tabs_children,
                active_tab="knowledge-tab-opensource",
            ),
        ]
    )


if __name__ == "__main__":
    # For testing this component independently
    app_test = dash.Dash(__name__, external_stylesheets=[dbc.themes.BOOTSTRAP])

    # The render_knowledge_garden_tab now produces the full tabbed layout
    app_test.layout = dbc.Container(
        [
            html.H1("Knowledge Garden Tab Test (Standalone)"),
            render_knowledge_garden_tab(),  # This will include the tabs and initial content
        ],
        fluid=True,
        className="py-4",
    )

    logger.info("Running standalone test for knowledge_garden_tab.py...")
    logger.info(f"Displaying max {MAX_ARTICLES_PER_SOURCE} articles per tab, sorted by date.")
    logger.info("Expected knowledge JSON files relative to project root, e.g., data/futuretools/futuretoolsnews.json")
    logger.info("Check console for warnings about missing files or parsing errors, especially date parsing.")
    app_test.run(debug=True, port=8053)
