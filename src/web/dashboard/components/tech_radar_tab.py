"""Technology Radar Tab — cloud, GenAI, AI, and self-hosting trends.

Aggregates technology news from multiple sources to track the latest trends
and updates across cloud computing, generative AI, artificial intelligence,
and self-hosted applications/tools. Consolidates sources that were previously
scattered across the News tab (Google AI Blog, KDnuggets, Cloud Updates) plus
dedicated sources: selfh.st + LinuxServer.io (self-hosting), the Hacker News
front page via Algolia (discussion), the r/SelfHosted + r/homelab community
pulse from the reddit_unified ETL, the T-070 additions: Lobsters (dev
link-aggregator), Phoronix (Linux/hardware), and the Unraid community forums
(spec 13 source table), plus the T-078 additions: GitHub Trending (open
source), ServeTheHome (server hardware) and Xataka (Spanish tech media),
and the T-082 additions: Lemmy communities (federated self-hosting pulse),
Product Hunt (product launches) and the Azure blog (cloud). The GCP blog
was probed too but all of its feed URLs now serve HTML, not RSS. The T-048
TR-F2 momentum panel tracks weekly mention momentum per technology from the
M5 snapshot history (spec 13).
"""

import json
import math
import os
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from functools import cache
from itertools import combinations
from typing import Any

import dash
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
from dash import ALL, Input, Output, dcc, html
from dash.exceptions import PreventUpdate

from src.constants.months import MONTHS_ES
from src.etl.github.stack_eol_etl import eol_badge
from src.exceptions.base import error_text
from src.utils.datetime_utils import sortable_date
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.shared.cache import TTLDataCache, read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.table import create_refresh_button
from src.web.dashboard.search_utils import create_search_input, filter_content, highlight_segments
from src.web.dashboard.source_names import SOURCE_NAMES
from src.web.dashboard.utils import DARK_FIGURE, DROPDOWN_LABELS, GRAPH_CONFIG

logger = get_logger(__name__)

# Source definitions: key -> (label, data file path relative to data/, icon).
# A source may read several files ("files") which are merged and de-duplicated
# — used by the community-pulse column (r/SelfHosted + r/homelab, spec 13).
RADAR_SOURCES: list[dict[str, Any]] = [
    {"key": "google_ai", "label": "🧠 Google AI Blog", "file": "news/google_ai_blog_latest.json", "category": "AI"},
    {"key": "verge_ai", "label": "⚡ The Verge AI", "file": "news/verge_ai_latest.json", "category": "AI"},
    # T-075: newest models from the public ollama.com/library (server-rendered,
    # verified stable). ETL: src/etl/ai_platforms/ollama_library_etl.py.
    {"key": "ollama", "label": "🦙 Ollama", "file": "ai_platforms/ollama_library_latest.json", "category": "Local LLM"},
    # T-407: the trending models of Replicate, from the keyed ETL of the same folder. Without REPLICATE_API_TOKEN the ETL
    # skips itself and the file is never written: the column then says why it is empty, in its own words ("empty").
    # ETL: src/etl/ai_platforms/replicate_models_etl.py.
    {"key": "replicate_trending", "label": "🔮 Replicate", "file": "ai_platforms/replicate_trending_latest.json", "category": "AI", "empty": "Sin la clave de Replicate (REPLICATE_API_TOKEN en .env) no corre."},
    {"key": "kdnuggets", "label": "📊 KDnuggets", "file": "kdnuggets/kdnuggets.json", "category": "Data Science"},
    {"key": "cloud_updates", "label": "☁️ Cloud Updates", "file": "cloud_updates/cloud_updates_latest.json", "category": "Cloud"},
    # T-082: Azure blog — widens cloud coverage beyond the AWS-centric
    # cloud_updates aggregate (which has no Azure feed). ETL:
    # src/etl/news/news_get_azure_blog.py.
    {"key": "azure_blog", "label": "☁️ Azure Blog", "file": "news/azure_blog_latest.json", "category": "Cloud"},
    {"key": "selfhosted", "label": "🏠 Self-Hosted", "file": "selfhosted/selfhosted_latest.json", "category": "Self-Hosting"},
    {
        "key": "reddit_pulse",
        "label": "💬 r/SelfHosted + r/homelab",
        "files": ["reddit_unified/SelfHosted_latest.json", "reddit_unified/homelab_latest.json"],
        "category": "Self-Hosting",
    },
    # T-070: Unraid community threads — Invision feed from forums.unraid.net
    # (the user runs Unraid; forums.unraid.tv is dead). T-075 switched the feed
    # to the focused News & Announcements forum (/forum/7-announcements.xml/,
    # signal over noise) with the all-topics aggregate as fallback. ETL:
    # src/etl/news/news_get_unraid_forums.py.
    {"key": "unraid_forums", "label": "🟠 Unraid Announcements", "file": "news/unraid_forums_latest.json", "category": "Self-Hosting"},
    # T-082: Lemmy !selfhosted + !homelab (lemmy.world native RSS, merged in
    # one file) — federated sibling of the reddit community pulse with a
    # different, non-overlapping community. ETL: src/etl/news/news_get_lemmy.py.
    {"key": "lemmy", "label": "🍋 Lemmy", "file": "news/lemmy_latest.json", "category": "Self-Hosting"},
    {"key": "infoq", "label": "🏗️ InfoQ", "file": "infoq/infoq_news.json", "category": "Engineering"},
    {"key": "thenewstack", "label": "🧱 The New Stack", "file": "thenewstack/thenewstack_news.json", "category": "Cloud-Native"},
    # T-070: Phoronix — Linux/hardware news for the homelab angle. ETL:
    # src/etl/news/news_get_phoronix.py.
    {"key": "phoronix", "label": "🐧 Phoronix", "file": "news/phoronix_latest.json", "category": "Linux/Hardware"},
    # T-078: ServeTheHome — server/homelab hardware news next to Phoronix.
    # ETL: src/etl/news/news_get_sth.py.
    {"key": "servethehome", "label": "🔧 ServeTheHome", "file": "news/servethehome_latest.json", "category": "Linux/Hardware"},
    {"key": "changelog", "label": "🔄 Changelog", "file": "changelog/changelog_news.json", "category": "Open Source"},
    # T-078: GitHub trending repos — github.com/trending server-rendered HTML
    # (verified stable; selectors are structure-based because GitHub A/B-tests
    # utility class names). ETL: src/etl/github/github_trending_etl.py.
    {"key": "github_trending", "label": "🐙 GH Trending", "file": "github/github_trending_latest.json", "category": "Open Source"},
    # T-082: Product Hunt front-page launches (keyless Atom feed, capped 25).
    # The only Product Hunt source since T-132 (2026-11-30): Shopping + Scavenging reads this
    # file too, and the GraphQL-or-RSS ETL that wrote mock-shaped records left the cycle.
    # ETL: src/etl/news/news_get_producthunt_radar.py.
    {"key": "producthunt", "label": "🚀 Product Hunt", "file": "news/producthunt_radar_latest.json", "category": "Products"},
    {"key": "hn_frontpage", "label": "🗞️ Hacker News", "file": "news/hn_frontpage_latest.json", "category": "Discussion"},
    # T-070: Lobsters — dev link-aggregator (existing ETL hardened to the Wired
    # pattern): src/etl/news/news_get_lobsters.py. Also feeds the Knowledge Garden tab.
    {"key": "lobsters", "label": "🦞 Lobsters", "file": "news/lobsters_latest.json", "category": "Engineering"},
    {"key": "wired", "label": "🔗 Wired", "file": "news/wired_latest.json", "category": "Tech Media"},
    {"key": "mit_techreview", "label": "🔬 MIT Tech Review", "file": "news/mit_techreview_latest.json", "category": "Emerging Tech"},
    # T-078: Xataka — biggest Spanish tech blog, dedicated radar column
    # (the News tab's spanish_tech ETL only mixes it into an aggregate).
    # ETL: src/etl/news/news_get_xataka.py.
    {"key": "xataka", "label": "🇪🇸 Xataka", "file": "news/xataka_latest.json", "category": "Tech Media ES"},
    # TR-F4 "Mi stack": GitHub releases of the self-hosted stack, from
    # src/etl/github/stack_releases_etl.py. ``own_tab`` keeps its column out
    # of the "Por fuente" grid (it lives on its dedicated subtab) while the
    # single controller callback still owns its output id; ``per_item_label``
    # badges each unified-feed row with the release's repo name; ``row_style``
    # renders it as release rows instead of article cards.
    {
        "key": "mi_stack",
        "label": "🧮 Mi stack",
        "file": "github/stack_releases_latest.json",
        "category": "Mi Stack",
        "own_tab": True,
        "per_item_label": "repo",
        "row_style": "release",
    },
]

MAX_ITEMS_PER_SOURCE = 25
# T-070: bumped 100 → 120 — three added sources (~75 fresh items) now compete
# for the newest-first window, so 100 starved older per-source rows.
# T-078: bumped 120 → 140 — three more sources add up to ~55 fresh items
# (trending ≤25, ServeTheHome ~6, Xataka 25) that are mostly "today" news and
# would otherwise crowd the tail of the window.
# T-082: bumped 140 → 160 — three more sources add up to ~65 fresh items
# (Lemmy ≤30, Product Hunt 25, Azure ~10) that are mostly recent-launch news
# and would otherwise crowd the tail of the window.
MAX_UNIFIED_ITEMS = 160  # cap for the TR-F3 "Todos" merged feed

# ⭐ Saved-items toggle (T-053): only the unified "🔄 Todos" feed rows get a
# star (NOT the per-source card columns). Pattern id type per tab, shared
# persistence with Knowledge Garden via data/garden/saved_items.json.
TECH_RADAR_SAVE_BTN_TYPE = "tech-radar-save-btn"

# Fields checked (with nested metadata fallback) when searching/filtering.
_SEARCHABLE_FIELDS = ["title", "summary", "description"]

# Spec 13 M4: read-through cache (5 min TTL) so the tab stops hitting disk on
# every render; the refresh button bypasses it via force_refresh.
_RADAR_CACHE = TTLDataCache(ttl_seconds=300)


def _source_files(source: dict[str, Any]) -> list[str]:
    """Return every data file a radar source reads (one or many)."""
    return list(source.get("files") or [source.get("file")])


def _read_file(file_rel: str) -> list[dict[str, Any]]:
    """Read one data file relative to the project data dir."""
    data_path = os.path.join(get_project_root(), "data", file_rel)
    if not os.path.exists(data_path):
        return []
    try:
        data = json.loads(read_text(data_path))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _load_all_source_data(force_refresh: bool = False) -> dict[str, list[dict[str, Any]]]:
    """Load every radar file once per TTL window into a {file: articles} map."""

    def _loader() -> dict[str, list[dict[str, Any]]]:
        files = {f for source in RADAR_SOURCES for f in _source_files(source) if f}
        return {file_rel: _read_file(file_rel) for file_rel in sorted(files)}

    return _RADAR_CACHE.get(_loader, force_refresh=force_refresh)


def _load_source_data(source: dict[str, Any], all_data: dict[str, list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """Load a source's articles, merging + de-duplicating when it reads several files."""
    if all_data is None:
        all_data = _load_all_source_data()
    articles: list[dict[str, Any]] = []
    seen: set[str] = set()
    for file_rel in _source_files(source):
        for raw in all_data.get(file_rel, []):
            if not isinstance(raw, dict):
                continue
            key = raw.get("link") or raw.get("url") or raw.get("title", "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            articles.append(raw)
    return articles


def _sortable_date(article: dict[str, Any]) -> float:
    """Best-effort epoch for date-desc sorting; undated articles sort last.

    A date is read by the one reader of the project (``src/utils/datetime_utils.py``), so an article is dated the same
    here as in the search index, the public API and the weekly digest, whatever the zone of the machine (T-390).
    """
    return sortable_date(article.get("published") or article.get("published_at") or article.get("fetched_at"))


def _normalize_article(article: dict[str, Any]) -> dict[str, Any]:
    """Flatten nested metadata so heterogeneous ETL outputs render uniformly.

    The KDnuggets ETL nests summary/tags inside ``metadata`` and uses
    ``published_at`` instead of ``published``; other ETLs use top-level keys.
    Reddit posts (community-pulse column) carry score/comments instead of a
    summary, so one is synthesized for the cards.
    """
    if not isinstance(article, dict):
        return {}
    metadata = article.get("metadata") or {}
    if not article.get("summary"):
        article["summary"] = metadata.get("summary", "") or metadata.get("description", "")
    if not article.get("summary") and ("score" in article or "num_comments" in article):
        article["summary"] = f"⬆ {article.get('score', 0)} · 💬 {article.get('num_comments', 0)} · r/{article.get('subreddit', '')}"
    if article.get("summary"):
        # Reddit/atom summaries arrive as HTML fragments — show plain text.
        article["summary"] = re.sub(r"<[^>]+>", "", article["summary"]).strip()
    if not article.get("description"):
        article["description"] = article.get("summary", "")
    if not article.get("published"):
        article["published"] = article.get("published_at", "") or article.get("fetched_at", "")
    if not article.get("link"):
        article["link"] = article.get("url", "")
    return article


def _build_article_card(article: dict[str, Any]) -> dbc.Card:
    """Build a card for a single article."""
    title = article.get("title", "Untitled")
    link = article.get("link", article.get("url", "#"))
    summary = article.get("summary", article.get("description", ""))
    published = article.get("published", article.get("fetched_at", ""))
    if summary:
        summary = summary[:200] + "…" if len(summary) > 200 else summary
    return dbc.Card(
        dbc.CardBody(
            [
                html.H6(
                    html.A(title, href=link, target="_blank", className="text-decoration-none"),
                    className="mb-1",
                ),
                html.Small(published[:10] if published else "", className="text-muted") if published else None,
                html.P(summary, className="small text-muted mt-1 mb-0") if summary else None,
            ]
        ),
        className="mb-2 shadow-sm",
    )


def _render_source_section(source: dict[str, Any], search_term: str | None = None, all_data: dict[str, list[dict[str, Any]]] | None = None) -> list:
    """Render one source's articles as a column of cards, optionally filtered."""
    if source.get("row_style") == "release":
        return _render_stack_section(source, search_term=search_term, all_data=all_data)
    articles = [_normalize_article(a) for a in _load_source_data(source, all_data)]
    if not articles:
        return [
            html.H6(source["label"], className="mb-2"),
            dbc.Alert(source.get("empty") or f"No data yet. Run the ETL for {source['label'].split(' ', 1)[-1]}.", color="light", className="small"),
        ]
    if search_term:
        articles = filter_content(search_term, articles, _SEARCHABLE_FIELDS)
        if not articles:
            return [
                html.H6(source["label"], className="mb-2"),
                dbc.Alert(f"No articles matching '{search_term}'.", color="light", className="small"),
            ]
    # Spec 13 M4: newest first regardless of file order; undated last.
    articles.sort(key=_sortable_date, reverse=True)
    articles = articles[:MAX_ITEMS_PER_SOURCE]
    return [
        html.H6(source["label"], className="mb-2"),
        html.Small(f"{len(articles)} articles", className="text-muted mb-2 d-block"),
        *[_build_article_card(a) for a in articles],
    ]


def _render_stack_section(source: dict[str, Any], search_term: str | None = None, all_data: dict[str, list[dict[str, Any]]] | None = None) -> list:
    """Render the TR-F4 "Mi stack" releases as unified-style rows (one row per release).

    Each row badges the repo name (the "service I run") and the release
    category, reusing the unified-feed row style; newest release first.
    """
    releases = [_normalize_article(a) for a in _load_source_data(source, all_data)]
    if not releases:
        return [
            html.H6(source["label"], className="mb-2"),
            dbc.Alert(f"No data yet. Run the ETL for {source['label'].split(' ', 1)[-1]} (src/etl/github/stack_releases_etl.py).", color="light", className="small"),
            *_render_stack_eol_section(),
        ]
    if search_term:
        releases = filter_content(search_term, releases, _SEARCHABLE_FIELDS)
        if not releases:
            return [
                html.H6(source["label"], className="mb-2"),
                dbc.Alert(f"No releases matching '{search_term}'.", color="light", className="small"),
            ]
    releases.sort(key=_sortable_date, reverse=True)
    releases = releases[:MAX_ITEMS_PER_SOURCE]
    repos = sorted({str(r.get("repo")) for r in releases if r.get("repo")})
    rows = [_render_unified_row(release, str(release.get("repo") or source["label"]), "release", search_term) for release in releases]
    return [
        html.H6(source["label"], className="mb-2"),
        html.Small(f"{len(releases)} releases · {', '.join(repos)}", className="text-muted mb-2 d-block"),
        html.Ul(rows, className="mb-0"),
        *_render_stack_eol_section(),
    ]


# T-092: support-cycle awareness from src/etl/github/stack_eol_etl.py — the
# third stack-health pillar (releases + CVEs + EOL). Keyed by product label
# so the badge can also reach the per-service rows if coverage ever lands.
STACK_EOL_FILE = "stack/eol_latest.json"


def _load_stack_eol() -> dict[str, Any] | None:
    """Load the EOL envelope; missing or corrupt file → None (no section)."""
    data_path = os.path.join(get_project_root(), "data", STACK_EOL_FILE)
    if not os.path.exists(data_path):
        return None
    try:
        data = json.loads(read_text(data_path))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _render_stack_eol_section() -> list:
    """Render the "⏳ EOL" badge card for every mapped stack product (T-092).

    One row per product from ``data/stack/eol_latest.json`` with the tier
    badge from :func:`src.etl.github.stack_eol_etl.eol_badge`: red EOL within
    90 days or past, orange within 180 days, white fine or no date, dash not
    covered by endoflife.date. Returns ``[]`` (no section at all) until the
    ETL has run.
    """
    data = _load_stack_eol()
    if not data:
        return []
    products = [p for p in data.get("products", []) if isinstance(p, dict)]
    if not products:
        return []
    rows = []
    for product in products:
        symbol, _tier = eol_badge(product)
        if product.get("tracked") and product.get("nearest_eol"):
            days = product.get("days_to_eol")
            horizon = f"{days} d" if days is not None and days >= 0 else (f"hace {-days} d" if days is not None else "")
            detail = f"fin de vida {product['nearest_eol']}" + (f" ({horizon})" if horizon else "")
        elif product.get("tracked"):
            detail = "sin fecha de fin de vida publicada"
        else:
            detail = "endoflife.date no lo sigue"
        cycles = product.get("cycles") or []
        newest = str(cycles[0].get("latest_release") or cycles[0].get("cycle") or "") if cycles else ""
        rows.append(
            html.Li(
                [
                    html.Span(f"{symbol} ", className="me-1"),
                    html.Strong(str(product.get("label") or product.get("product") or "?")),
                    (f" · {newest}" if newest else ""),
                    f" · {detail}",
                ],
                className="mb-1 small",
            )
        )
    return [
        dbc.Card(
            [
                dbc.CardHeader(html.H6("⏳ Fin de vida y ciclos de soporte — endoflife.date", className="mb-0")),
                dbc.CardBody(html.Ul(rows, className="mb-0 list-unstyled")),
            ],
            className="mt-3 shadow-sm",
        ),
    ]


# Curated technology dictionary (spec 13 TR-F1 v1): canonical name -> quadrant.
# One entry per technology: another spelling of one is listed in TECH_ALIASES
# below, not as an entry of its own.
# Quadrants follow the ThoughtWorks vocabulary: Techniques / Tools / Platforms / Languages & Frameworks.
TECH_DICTIONARY: dict[str, str] = {
    # Languages & frameworks
    "python": "Languages & Frameworks",
    "rust": "Languages & Frameworks",
    "golang": "Languages & Frameworks",
    "typescript": "Languages & Frameworks",
    "javascript": "Languages & Frameworks",
    "java": "Languages & Frameworks",
    "react": "Languages & Frameworks",
    "vue": "Languages & Frameworks",
    "svelte": "Languages & Frameworks",
    "next.js": "Languages & Frameworks",
    "django": "Languages & Frameworks",
    "flask": "Languages & Frameworks",
    "fastapi": "Languages & Frameworks",
    "spring": "Languages & Frameworks",
    "tailwind": "Languages & Frameworks",
    "flutter": "Languages & Frameworks",
    "swift": "Languages & Frameworks",
    "kotlin": "Languages & Frameworks",
    # Platforms
    "kubernetes": "Platforms",
    "docker": "Platforms",
    "aws": "Platforms",
    "gcp": "Platforms",
    "azure": "Platforms",
    "cloudflare": "Platforms",
    "vercel": "Platforms",
    "github": "Platforms",
    "gitlab": "Platforms",
    "linux": "Platforms",
    "nginx": "Platforms",
    "home assistant": "Platforms",
    "raspberry pi": "Platforms",
    "unraid": "Platforms",
    "proxmox": "Platforms",
    "steam": "Platforms",
    # Tools
    "terraform": "Tools",
    "ansible": "Tools",
    "postgres": "Tools",
    "mysql": "Tools",
    "redis": "Tools",
    "sqlite": "Tools",
    "mongodb": "Tools",
    "grafana": "Tools",
    "prometheus": "Tools",
    "n8n": "Tools",
    "hugging face": "Tools",
    "ollama": "Tools",
    "vscode": "Tools",
    "neovim": "Tools",
    "obsidian": "Tools",
    "docker compose": "Tools",
    "traefik": "Tools",
    # Techniques
    "rag": "Techniques",
    "fine-tuning": "Techniques",
    "rlhf": "Techniques",
    "distillation": "Techniques",
    "quantization": "Techniques",
    "mlops": "Techniques",
    "ci/cd": "Techniques",
    "tdd": "Techniques",
    "microservices": "Techniques",
    "serverless": "Techniques",
    "edge computing": "Techniques",
    "vector database": "Techniques",
    "agent": "Techniques",
    # AI models treated as Tools (bubbles sized by mentions)
    "llama": "Tools",
    "gpt": "Tools",
    "claude": "Tools",
    "gemini": "Tools",
    "mistral": "Tools",
    "deepseek": "Tools",
    "qwen": "Tools",
}

# How else a technology of the dictionary is written: its mentions count with
# the canonical name and it draws no bubble of its own. Each of these used to
# be a dictionary key, so "k8s" was a technology apart from "kubernetes", with
# a bubble and a ring of its own on a fraction of the mentions (T-201).
TECH_ALIASES: dict[str, tuple[str, ...]] = {
    "kubernetes": ("k8s",),
    "postgres": ("postgresql",),
    "agent": ("agents",),
}

_QUADRANT_ORDER = ["Techniques", "Tools", "Platforms", "Languages & Frameworks"]
_RING_ORDER = ["Adopt", "Trial", "Assess", "Hold"]
# The row each ring is drawn on, from the bottom. Hold is in the vocabulary, but no mention count maps to it.
_RING_ROW = {ring: row for row, ring in enumerate(reversed(_RING_ORDER[:3]))}

# Every bubble of a quadrant-and-ring cell used to sit on the cell's one point: the biggest hid the rest and
# their names landed on one another. They now take slots in order, most mentioned first: three on the ring line,
# then rows on the side of the cell that has room. Offsets are in axis units: one unit is a column wide or a
# ring high.
_ROW_STEP = 0.6  # two rows apart: with a ring one unit high, a bubble keeps room for the name under the one above it
_THREE_SEATS = (0.0, -0.28, 0.28)
_FOUR_SEATS = (-0.14, 0.14, -0.38, 0.38)


def _cell_slot(index: int) -> tuple[float, int]:
    """The slot of the ``index``-th bubble of a cell: (offset from the centre of the column, rows away from the ring line).

    The rows alternate four and three seats, each offset from the one below, so that a name lands in the gap
    between two names of the row under it.
    """
    if index < 3:
        return _THREE_SEATS[index], 0
    pair, seat = divmod(index - 3, 7)  # a pair of rows holds seven
    if seat < 4:
        return _FOUR_SEATS[seat], 2 * pair + 1
    return _THREE_SEATS[seat - 4], 2 * pair + 2


def _label_sides(offsets: Sequence[float]) -> list[str]:
    """The side of its bubble that the name of every seat starts on, in the order the offsets come.

    Left to right, below, above, below: neighbours in a row are a quarter of a column apart and their names are
    20 to 90 px wide, so with every name under its bubble they ran into one another (T-202). On alternate sides
    of the bubbles, two names share a band only two seats apart. ``_name_sides`` then moves the ones that meet.
    """
    sides = [""] * len(offsets)
    for rank, seat in enumerate(sorted(range(len(offsets)), key=offsets.__getitem__)):
        sides[seat] = "bottom" if rank % 2 == 0 else "top"
    return sides


# The plot keeps its scale whatever the rows ask: a ring 150 px high, so two rows stay 90 px apart and the name under
# an upper bubble clears the lower one (rows are 0.6 of a ring apart). It used to be 490 px whatever the axes spanned,
# and the room a name needs, which is measured in pixels, shrank with every row a cell added: three rows above the
# Adopt line left 66 px between rows, and on the public radar of 2026-12-01 six names lay over foreign bubbles at
# 1000 px (T-273); fifteen in one cell left 57 px and crushed the ring (T-237). The plot grows with the rows now, from
# 490 px up to a ceiling; past it the scale gives way again. The room a name needs is turned into axis units from the
# span it is drawn on.
_RING_PX = 150
_PLOT_MIN_HEIGHT, _PLOT_MAX_HEIGHT = 490, 900
_MARGINS = {"l": 60, "r": 70, "t": 30, "b": 40}
_NAME_ROOM = 22  # px from the edge of a bubble to the far side of its name: Plotly's gap, the 13 px line, and two to spare
_EDGE_PAD = 0.3  # axis units of air around the outermost bubble when no name hangs towards that edge

# Where Plotly draws a name around its bubble, in pixels, with the 11 px font of the plot: a line 13 px high, 8 px above
# the top of the bubble and 4 px under its bottom. Measured in a browser on the radar itself (T-202).
_NAME_HEIGHT, _NAME_ABOVE, _NAME_BELOW = 13, 8, 4
# The width of a character in thousandths of an em, after Arial. The plot asks for Open Sans first: where it is
# installed it draws a tenth wider than Arial, so every name is counted a quarter wider than Arial draws it and the
# room it is given covers both fonts.
_CHAR_EM = {
    " ": 278,
    "a": 556,
    "b": 556,
    "c": 500,
    "d": 556,
    "e": 556,
    "f": 278,
    "g": 556,
    "h": 556,
    "i": 222,
    "j": 222,
    "k": 500,
    "l": 222,
    "m": 833,
    "n": 556,
    "o": 556,
    "p": 556,
    "q": 556,
    "r": 333,
    "s": 500,
    "t": 278,
    "u": 556,
    "v": 500,
    "w": 722,
    "x": 500,
    "y": 500,
    "z": 500,
}
_NAME_SCALE = 1.23
# A column of the plot is this wide on a screen 1000 px across, the narrowest desktop the names are kept apart for: on a wider
# one the columns only get wider, and the names, which keep theirs, further apart. Measured on the radar in Chromium at 100 %
# zoom (2026-12-01, T-268): the figure is 926 px wide there, and the plot 744, as 79 px go to the y-axis title and labels
# and 103 to the right margin and the colour bar.
_COLUMN_PX = 186
# The figure keeps this width, the one it has on a screen 1000 px across: on a narrower screen it scrolls sideways inside its
# card, as a table does, instead of shrinking under names that keep their size (T-266: at 390 px the plot was 328 px wide
# and 22 pairs of names lay on one another, in every engine).
_FIGURE_MIN_WIDTH = 926
_NAME_CLEARANCE = 7  # px of air between two names: rows are 92 px apart, so 6 is the most two big bubbles leave between a name under the upper one and a name over the lower one
_BUBBLE_CLEARANCE = 2  # px of air between a name and a bubble: it must not touch the disc, and a name close to it reads all the same
_OTHER = {"top": "bottom", "bottom": "top"}
_SLIDE_STEP = 2  # px at the narrowest column between the spots a name may slide to, the nearest to its bubble first
_SLIDE_COST = 1.0  # what a pixel of slide costs against the clash it takes away: nothing slides while no name meets another, and of two ways out the shorter one slides
_PLOT_X = (-0.5, len(_QUADRANT_ORDER) - 0.5)  # the x axis, a column per quadrant: a slid name stays within it


@cache
def _name_width(name: str) -> float:
    """How wide a name comes out in pixels, on the wide side."""
    return sum(_CHAR_EM.get(character, 556) for character in name) * 11 / 1000 * _NAME_SCALE


def _name_box(bubble: tuple[float, float, float, str], side: str, unit_px: float, shift: float = 0.0) -> tuple[float, float, float, float]:
    """Where the name of a bubble lands: (left, top, right, bottom) in pixels, from the top left of the plot.

    ``bubble`` is (x in axis units, y in axis units, radius in px, name), ``unit_px`` how many pixels a ring is
    high once the axes are set, and ``shift`` how far the name slides along its row, in pixels.
    """
    x, y, radius, name = bubble
    half, centre_x, centre_y = _name_width(name) / 2, x * _COLUMN_PX + shift, -y * unit_px
    if side == "top":
        return centre_x - half, centre_y - radius - _NAME_ABOVE - _NAME_HEIGHT, centre_x + half, centre_y - radius - _NAME_ABOVE
    return centre_x - half, centre_y + radius + _NAME_BELOW, centre_x + half, centre_y + radius + _NAME_BELOW + _NAME_HEIGHT


def _overlap(first: tuple[float, float, float, float], second: tuple[float, float, float, float], air: float = _NAME_CLEARANCE) -> float:
    """The area two boxes share once each has grown by half the air they must keep."""
    width = min(first[2], second[2]) - max(first[0], second[0]) + air
    height = min(first[3], second[3]) - max(first[1], second[1]) + air
    return width * height if width > 0 and height > 0 else 0.0


def _overlap_circle(box: tuple[float, float, float, float], bubble: tuple[float, float, float, str], unit_px: float, air: float = _BUBBLE_CLEARANCE) -> float:
    """How far a box reaches into a bubble drawn as the circle it is: the depth squared, or nothing when it clears it."""
    x, y, radius, _ = bubble
    centre_x, centre_y = x * _COLUMN_PX, -y * unit_px
    depth = radius + air - math.hypot(min(max(centre_x, box[0]), box[2]) - centre_x, min(max(centre_y, box[1]), box[3]) - centre_y)
    return depth * depth if depth > 0 else 0.0


def _name_sides(bubbles: list[tuple[float, float, float, str]], preferred: list[str], unit_px: float) -> list[str]:
    """The side of its bubble that every name ends on: the one its row gives it when nothing meets, the other otherwise (T-202).

    Every name starts under or over its bubble as its row says. From there the name that meets another name, or
    another bubble, on that side changes sides, the one that meets most first, for as long as a change takes
    something away. Leaving the row costs a coin, so a row keeps its pattern when both sides are clear and the
    figure is the same from one render to the next. What meets is measured as area: a name over a bubble counts
    twice, since it is harder to read there. When no side is clear the names meet as little as they can.
    """
    sides = list(preferred)

    def clash(index: int, side: str) -> float:
        box = _name_box(bubbles[index], side, unit_px)
        return sum(_overlap(box, _name_box(other, sides[rank], unit_px)) + 2 * _overlap_circle(box, other, unit_px) for rank, other in enumerate(bubbles) if rank != index)

    for _ in range(2 * len(bubbles)):
        gains = [(clash(index, sides[index]) - clash(index, _OTHER[sides[index]]) - 1.0, index) for index in range(len(bubbles))]
        gain, index = max(gains, key=lambda pair: (pair[0], -pair[1]))  # ties go to the first seat
        if gain <= 1e-9:
            break
        sides[index] = _OTHER[sides[index]]
    return sides


def _name_slides(bubbles: list[tuple[float, float, float, str]], sides: list[str], unit_px: float, slides: list[float] | None = None) -> list[float]:
    """How far along its row every name slides, in px at the narrowest column: nothing while no name meets another (T-268).

    The sides are set, and two names of a row still meet: neighbours named on the same side have no better one
    («raspberry pi» and «cloudflare», Trial in Plataformas, on 2026-12-01). So the name with the most to gain slides along
    its row to the nearest spot where it meets no name and no bubble, and stays within the plot. A pixel of slide costs
    ``_SLIDE_COST``, so of two ways out the shorter one slides; a name that meets no name stays on its bubble (a graze of
    a bubble is the sides' business), and one that slid and no longer needs it comes back. ``slides`` is where to start,
    for sides that changed little. A slid name keeps half of the narrower of itself and its bubble over the bubble. The
    slide is a share of the column: on a wider screen it grows as the seats do, so what is clear at the narrowest column
    is clear at every width.
    """
    slides = [0.0] * len(bubbles) if slides is None else list(slides)
    boxes = [_name_box(bubble, side, unit_px, shift) for bubble, side, shift in zip(bubbles, sides, slides, strict=True)]  # where every name is now

    def clash(index: int, shift: float, limit: float = math.inf) -> float:
        """What the name meets at a shift, a bubble counting twice, and no further once it passes ``limit``."""
        box = _name_box(bubbles[index], sides[index], unit_px, shift)
        total = 0.0
        for rank, other in enumerate(bubbles):
            if rank != index:
                total += _overlap(box, boxes[rank]) + 2 * _overlap_circle(box, other, unit_px)
                if total >= limit:
                    break
        return total

    def spots(index: int):
        """The shifts a name may take, the nearest to its bubble first: within its cap, and never out of the plot nor further out than it already hangs."""
        _x, _y, radius, name = bubbles[index]
        left, _top, right, _bottom = _name_box(bubbles[index], sides[index], unit_px)
        room = min(_PLOT_X[0] * _COLUMN_PX - left, 0.0), max(_PLOT_X[1] * _COLUMN_PX - right, 0.0)
        cap = max(_name_width(name) / 2, radius)
        yield 0.0
        for step in range(1, int(cap / _SLIDE_STEP) + 1):
            for shift in (step * _SLIDE_STEP, -step * _SLIDE_STEP):
                if abs(shift) <= cap and room[0] <= shift <= room[1]:
                    yield shift

    def best_spot(index: int) -> tuple[float, float]:
        """(price, shift) of the spot where a name does best: what it meets there plus what the slide costs. The nearest spot comes first and wins a tie."""
        best = (math.inf, 0.0)
        for shift in spots(index):
            cost = _SLIDE_COST * abs(shift)
            met = clash(index, shift, best[0] - cost)
            if met + cost < best[0]:
                best = (met + cost, shift)
                if met <= 0:
                    break  # every spot further out costs more, and none can meet less than nothing
        return best

    for _ in range(2 * len(bubbles)):
        best = (0.0, -1, 0.0)
        for index in range(len(bubbles)):
            here = sum(_overlap(boxes[index], boxes[rank]) for rank in range(len(boxes)) if rank != index)  # the names it meets where it is
            if here <= 0 and slides[index] == 0:
                continue
            value, shift = best_spot(index)
            gain = here + _SLIDE_COST * abs(slides[index]) - value
            if gain > best[0] + 1e-9:
                best = (gain, index, shift)
        if best[1] < 0:
            break
        slides[best[1]] = best[2]
        boxes[best[1]] = _name_box(bubbles[best[1]], sides[best[1]], unit_px, best[2])
    return slides


def _place_names(bubbles: list[tuple[float, float, float, str]], preferred: list[str], unit_px: float) -> tuple[list[str], list[float]]:
    """The side and the slide of every name: the sides as ``_name_sides`` sets them and the slides that follow, then a name that,
    on its own seat, meets another name tries its other side with the slides computed again; the cheaper placement stays.

    The sides are chosen without knowing that a name can slide. On 2026-12-01 that kept «cloudflare» over its bubble, where
    it misses «home assistant» by a hair: the slide then cost 56 px, 44 of them «home assistant»'s, a name three times its
    bubble wide, while under its bubble the row clears with 20. So such a name is tried on its other side (what meets a
    bubble only was weighed already, a bubble counting twice), and the placement that costs least stays: in meetings, in
    slides, and in names off the pattern of their row. Every change lowers the price, so the trials end.
    """
    sides = _name_sides(bubbles, preferred, unit_px)
    slides = _name_slides(bubbles, sides, unit_px)

    def drawn(sides: list[str], slides: list[float]) -> list[tuple[float, float, float, float]]:
        return [_name_box(bubble, side, unit_px, shift) for bubble, side, shift in zip(bubbles, sides, slides, strict=True)]

    def price(boxes: list[tuple[float, float, float, float]], slides: list[float], sides: list[str]) -> float:
        meetings = sum(_overlap(first, second) for first, second in combinations(boxes, 2)) + 2 * sum(_overlap_circle(box, bubble, unit_px) for box, bubble in zip(boxes, bubbles, strict=True))
        return meetings + _SLIDE_COST * sum(abs(shift) for shift in slides) + sum(side != wanted for side, wanted in zip(sides, preferred, strict=True))

    for _ in range(len(bubbles)):
        boxes, home = drawn(sides, slides), drawn(sides, [0.0] * len(bubbles))
        best = (price(boxes, slides, sides), -1, sides, slides)
        for index in range(len(bubbles)):
            if not any(_overlap(home[index], boxes[rank]) for rank in range(len(boxes)) if rank != index):
                continue
            trial = sides[:index] + [_OTHER[sides[index]]] + sides[index + 1 :]
            trial_slides = _name_slides(bubbles, trial, unit_px, slides)  # from where the names are: what the other side no longer needs comes back
            value = price(drawn(trial, trial_slides), trial_slides, trial)
            if value < best[0] - 1e-9:
                best = (value, index, trial, trial_slides)
        if best[1] < 0:
            break
        sides, slides = best[2], best[3]
    return sides, slides


def _axis_range(bubbles: list[tuple[float, float, float, str]], sides: list[str], lowest: float, highest: float, plot_height: float) -> list[float]:
    """The y axis, from under the lowest name to over the highest: each end keeps room for the widest reach towards it, on a plot ``plot_height`` px tall."""
    span = highest - lowest
    up = max((radius + _NAME_ROOM for (_, y, radius, _), side in zip(bubbles, sides, strict=True) if y == highest and side == "top"), default=0.0)
    down = max((radius + _NAME_ROOM for (_, y, radius, _), side in zip(bubbles, sides, strict=True) if y == lowest and side == "bottom"), default=0.0)
    return [lowest - _edge_pad(down, span, plot_height), highest + _edge_pad(up, span, plot_height)]


def _plot_height(axis: Sequence[float]) -> int:
    """How many pixels the plot is tall for this y axis: ``_RING_PX`` a ring, within the floor and the ceiling."""
    return round(min(_PLOT_MAX_HEIGHT, max(_PLOT_MIN_HEIGHT, _RING_PX * (axis[1] - axis[0]))))


def _edge_pad(reach: float, span: float, plot_height: float) -> float:
    """Axis units to leave at one end of the y axis.

    ``reach`` is how far in pixels the outermost bubble and the name it hangs towards that edge extend from the
    bubble's centre; ``span`` is the distance between the outermost bubbles. Widening the axis shrinks the unit,
    which the formula accounts for, on a plot ``plot_height`` px tall.
    """
    return max(_EDGE_PAD, reach * (span + _EDGE_PAD) / (plot_height - reach))


# Precompiled word-boundary matchers for the curated dictionary — shared by the
# TR-F1 radar extraction and the TR-F2 momentum scan (single source of truth).
def _tech_pattern(tech: str) -> re.Pattern[str]:
    """One word-boundary matcher for a technology under its name and each of its aliases."""
    names = sorted((tech, *TECH_ALIASES.get(tech, ())), key=len, reverse=True)
    return re.compile(r"\b(?:" + "|".join(re.escape(name) for name in names) + r")\b")


_TECH_MATCHERS: dict[str, re.Pattern[str]] = {tech: _tech_pattern(tech) for tech in TECH_DICTIONARY}


def _extract_tech_mentions(all_data: dict[str, list[dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """Scan every radar source for dictionary-tech mentions.

    Returns one record per detected technology with mention counts, the
    sources that mentioned it and example articles for the hover.
    """
    if all_data is None:
        all_data = _load_all_source_data()
    combined: dict[str, dict[str, Any]] = {}
    for source in RADAR_SOURCES:
        for raw in _load_source_data(source, all_data):
            article = _normalize_article(raw)
            text = f"{article.get('title', '')} {article.get('summary', '')}".lower()
            for tech, quadrant in TECH_DICTIONARY.items():
                if _TECH_MATCHERS[tech].search(text):
                    entry = combined.setdefault(
                        tech,
                        {"tech": tech, "quadrant": quadrant, "mentions": 0, "sources": set(), "examples": []},
                    )
                    entry["mentions"] += 1
                    entry["sources"].add(source["label"])
                    if len(entry["examples"]) < 3:
                        entry["examples"].append(article.get("title", "")[:80])

    records = []
    for entry in combined.values():
        if entry["mentions"] >= 2:  # noise floor: single mentions skipped
            ring = _RING_ORDER[min(3, entry["mentions"] // 3)]  # 2-2 Assess, 3-5 Trial, 6-8 Adopt, 9+ Hold cap
            if entry["mentions"] >= 6:
                ring = "Adopt"
            elif entry["mentions"] >= 3:
                ring = "Trial"
            else:
                ring = "Assess"
            records.append({**entry, "sources": sorted(entry["sources"]), "ring": ring})
    records.sort(key=lambda r: r["mentions"], reverse=True)
    return records[:40]


def _build_radar_figure(records: list[dict[str, Any]]) -> go.Figure:
    """Plotly scatter: a column per quadrant, a row per ring, bubble size by mentions, colour by number of sources."""
    fig = go.Figure()
    lowest = highest = 0.0
    if not records:
        fig.add_annotation(x=0.5, y=0.5, xref="paper", yref="paper", text="Todavía no hay menciones detectadas — ejecuta los ETL del radar", showarrow=False)
        fig.update_layout(**DARK_FIGURE, xaxis={"visible": False}, yaxis={"visible": False}, height=_PLOT_MIN_HEIGHT + _MARGINS["t"] + _MARGINS["b"])
        return fig

    cells: list[tuple[str, list[dict[str, Any]], list[tuple[float, float]], list[float], list[str]]] = []
    for column, quadrant in enumerate(_QUADRANT_ORDER):
        subset = [r for r in records if r["quadrant"] == quadrant]
        if not subset:
            continue
        spots = []
        rows: dict[float, list[int]] = {}  # the bubbles of each row of the column: their names start on alternate sides
        taken: dict[str, int] = {}  # slots used per ring: a column holds one cell per ring
        for index, record in enumerate(subset):
            slot = taken[record["ring"]] = taken.get(record["ring"], -1) + 1
            dx, rows_away = _cell_slot(slot)
            side = -1 if record["ring"] == "Assess" else 1  # Assess is the bottom ring: its room is below it
            spots.append((column + dx, _RING_ROW[record["ring"]] + side * rows_away * _ROW_STEP))
            rows.setdefault(spots[-1][1], []).append(index)
        preferred = ["bottom center"] * len(subset)
        for members in rows.values():
            for index, name_side in zip(members, _label_sides([spots[index][0] for index in members]), strict=True):
                preferred[index] = f"{name_side} center"
        sizes = [min(48, 10 + 9 * math.sqrt(r["mentions"])) for r in subset]
        cells.append((quadrant, subset, spots, sizes, preferred))
        lowest = min(lowest, min(y for _, y in spots))
        highest = max(highest, max(y for _, y in spots))

    # The names are placed on the axes the rows ask for, then again if the axes moved: a ring gets fewer pixels when an
    # axis widens, and so does the air between two rows. The plot follows the axis (a ring keeps its pixels), so the
    # scale the names were placed at is the one they are drawn at.
    bubbles = [(x, y, size / 2, record["tech"]) for _, subset, spots, sizes, _ in cells for (x, y), size, record in zip(spots, sizes, subset, strict=True)]
    preferred = [position.split(" ")[0] for *_, positions in cells for position in positions]
    axis, plot_height = _axis_range(bubbles, preferred, lowest, highest, _PLOT_MIN_HEIGHT), _PLOT_MIN_HEIGHT
    for _ in range(3):
        sides, slides = _place_names(bubbles, preferred, plot_height / (axis[1] - axis[0]))
        wider = _axis_range(bubbles, sides, lowest, highest, plot_height)
        taller = _plot_height(wider)
        settled = abs(taller - plot_height) < 1 and (wider[1] - wider[0] - (axis[1] - axis[0])) < 0.02 * (axis[1] - axis[0])
        axis, plot_height = wider, taller
        if settled:
            break
    # Once more as the axes end up: the names at the scale they are drawn at, and the axis as their sides leave it.
    sides, slides = _place_names(bubbles, preferred, plot_height / (axis[1] - axis[0]))
    axis = _axis_range(bubbles, sides, lowest, highest, plot_height)

    # One colour bar for the four traces (T-274): the colour of a bubble is its number of sources on the scale of the
    # whole radar. Each trace used to carry its own, and the bar took the range of the last one, so a bubble of the same
    # count came out a different colour in another quadrant.
    fewest = min(len(record["sources"]) for record in records)
    most = max(len(record["sources"]) for record in records)
    first = 0
    for quadrant, subset, spots, sizes, _ in cells:
        positions = [f"{side} center" for side in sides[first : first + len(subset)]]
        along = [slide / _COLUMN_PX for slide in slides[first : first + len(subset)]]  # a share of the column, as the seats are
        first += len(subset)
        fig.add_trace(
            go.Scatter(
                x=[x for x, _ in spots],
                y=[y for _, y in spots],
                text=[r["tech"] for r in subset],
                customdata=[[r["mentions"], len(r["sources"]), ", ".join(r["sources"]), r["ring"], quadrant] for r in subset],
                mode="markers",
                marker={
                    "size": sizes,
                    "sizemode": "diameter",
                    "opacity": 0.8,
                    "color": [len(r["sources"]) for r in subset],
                    "coloraxis": "coloraxis",
                },
                name=quadrant,
                hovertemplate="<b>%{text}</b><br>%{customdata[3]} · %{customdata[4]}<br>Menciones: %{customdata[0]}<br>Fuentes (%{customdata[1]}): %{customdata[2]}<extra></extra>",
            )
        )
        # The names ride a trace of their own, on markers the size of their bubbles that draw nothing: Plotly sets a name a
        # quarter of a radius beyond the edge of the marker it belongs to, so they hang exactly where they did on the bubble
        # itself, and the point of a name may sit anywhere along its row (T-268).
        fig.add_trace(
            go.Scatter(
                x=[x + dx for (x, _), dx in zip(spots, along, strict=True)],
                y=[y for _, y in spots],
                text=[r["tech"] for r in subset],
                mode="markers+text",
                textposition=positions,
                textfont={"size": 11},
                marker={"size": sizes, "sizemode": "diameter", "color": "rgba(0, 0, 0, 0)", "opacity": 0},
                hoverinfo="skip",
            )
        )

    # Numeric axes under the names: a category axis has no room for a bubble beside its category.
    fig.update_layout(
        **DARK_FIGURE,
        xaxis_title="Cuadrante",
        yaxis_title="Anillo (madurez estimada por menciones)",
        xaxis={"tickvals": list(range(len(_QUADRANT_ORDER))), "ticktext": _QUADRANT_ORDER, "range": list(_PLOT_X), "gridcolor": "rgba(204, 214, 240, 0.10)"},
        yaxis={"tickvals": list(_RING_ROW.values()), "ticktext": list(_RING_ROW), "range": axis, "gridcolor": "rgba(204, 214, 240, 0.22)"},
        coloraxis={
            "colorscale": "Viridis",
            "cmin": fewest,
            "cmax": max(most, fewest + 1),
            "colorbar": {"title": "Fuentes", "thickness": 12, "len": 0.75, "tickvals": sorted({len(r["sources"]) for r in records} | {fewest + 1})},
        },
        height=plot_height + _MARGINS["t"] + _MARGINS["b"],
        showlegend=False,  # the colour is the number of sources, and the column already names the quadrant
        margin=_MARGINS,
    )
    return fig


def _render_radar_plot() -> dbc.Card:
    """Radar visualization card (spec 13 TR-F1)."""
    records = _extract_tech_mentions()
    return dbc.Card(
        [
            dbc.CardHeader(html.H6("📡 Radar — Tecnologías detectadas en las últimas publicaciones", className="mb-0")),
            # The figure brings its own height now (T-237): the plot grows with its rows, and a fixed 560 px here would squeeze it back.
            dbc.CardBody(dcc.Graph(id="tech-radar-plot", figure=_build_radar_figure(records), config=GRAPH_CONFIG, style={"minWidth": f"{_FIGURE_MIN_WIDTH}px"}), style={"overflowX": "auto"}),
            dbc.CardFooter(
                html.Small(
                    f"{len(records)} tecnologías detectadas (diccionario curado v1, ≥2 menciones). Tamaño = menciones; color = numero de fuentes.",
                    className="text-muted",
                )
            ),
        ],
        className="mb-3",
    )


# ---------------------------------------------------------------------------
# TR-F2 momentum (spec 13, T-048): weekly mentions per technology vs the
# 4-week moving average, from the M5 snapshot history. Each timestamped
# snapshot ({prefix}_{YYYYMMDD}_{HHMMSS}.json) is one observation; snapshots
# within a week are de-duplicated by article link so a story repeated across
# daily ETL runs counts once per week. "This week" = the week of the newest
# snapshot found (local data may lag the wall clock).
# ---------------------------------------------------------------------------

# Mean of the previous N weekly slots (spec: media móvil de 4 semanas).
MOMENTUM_BASELINE_WEEKS = 4
# |delta| in % below this counts as flat (noise band).
MOMENTUM_DELTA_THRESHOLD_PCT = 20.0
# Minimum baseline mentions/week before a % delta is judged at all —
# 1 → 3 mentions (+200%) is noise, not momentum.
MOMENTUM_MIN_BASELINE = 2.0
# Noise floor over the whole window: techs with fewer total mentions are skipped.
MOMENTUM_MIN_MENTIONS = 3
# Weeks with snapshot coverage needed before momentum is shown at all.
MOMENTUM_MIN_HISTORY_WEEKS = 2
# Window read from disk: current week + the previous 4 (older snapshots are
# skipped by filename timestamp, so stale history costs nothing).
MOMENTUM_WINDOW_WEEKS = MOMENTUM_BASELINE_WEEKS + 1
# Entries shown per list (Subiendo 🔺 / Bajando 🔻).
MOMENTUM_TOP_N = 5

# The snapshot scan is heavier than the latest-file load (up to ~5 weeks x
# every source), so it gets its own longer cache; the refresh button bypasses it.
_MOMENTUM_CACHE = TTLDataCache(ttl_seconds=1800)


def _week_start(moment: datetime) -> str:
    """ISO date (YYYY-MM-DD) of the Monday of ``moment``'s week (bucket key)."""
    monday = moment - timedelta(days=moment.weekday())
    return monday.strftime("%Y-%m-%d")


def _week_label(week_key: str) -> str:
    """Compact Spanish label for a week-start ISO date, e.g. '2026-08-24' -> '24 ago'."""
    try:
        moment = datetime.strptime(week_key, "%Y-%m-%d")
    except ValueError:
        return week_key
    return f"{moment.day} {MONTHS_ES[moment.month - 1]}"


def _momentum_snapshot_targets() -> list[tuple[str, str]]:
    """(dir, prefix) pairs whose timestamped snapshots feed the momentum scan.

    Derived from the RADAR_SOURCES data files (``news/google_ai_blog_latest.json``
    -> ``("news", "google_ai_blog")``; the KDnuggets live file ``kdnuggets/kdnuggets.json``
    -> ``("kdnuggets", "kdnuggets")``).
    """
    targets: list[tuple[str, str]] = []
    for source in RADAR_SOURCES:
        for file_rel in _source_files(source):
            if not file_rel:
                continue
            dir_rel, name = os.path.split(file_rel)
            prefix = os.path.splitext(name)[0]
            if prefix.endswith("_latest"):
                prefix = prefix[: -len("_latest")]
            targets.append((dir_rel, prefix))
    return list(dict.fromkeys(targets))  # de-dup, order preserved


def _scan_snapshot_mentions() -> dict[str, Any]:
    """Count dictionary-tech mentions per weekly bucket across radar snapshots.

    Only snapshots inside the last ``MOMENTUM_WINDOW_WEEKS`` weeks (relative to
    the newest snapshot found) are read — filename timestamps gate the reads.
    Articles are de-duplicated per (source prefix, week) by link/title so daily
    re-runs don't inflate counts. Returns the week keys (Mondays, ascending),
    per-tech weekly counts and per-week coverage (any snapshot in that week).
    """
    empty: dict[str, Any] = {"weeks": [], "counts": {}, "coverage": [], "weeks_with_data": 0}
    snapshots: list[tuple[datetime, str, str]] = []  # (ts, rel file path, prefix)
    root_data = os.path.join(get_project_root(), "data")
    for dir_rel, prefix in _momentum_snapshot_targets():
        folder = os.path.join(root_data, dir_rel)
        if not os.path.isdir(folder):
            continue
        for name in os.listdir(folder):
            match = re.fullmatch(rf"{re.escape(prefix)}_(\d{{8}})_(\d{{6}})\.json", name)
            if not match:
                continue
            ts = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
            snapshots.append((ts, f"{dir_rel}/{name}" if dir_rel else name, prefix))
    if not snapshots:
        return empty
    snapshots.sort(key=lambda s: s[0])
    ref_date = datetime.strptime(_week_start(snapshots[-1][0]), "%Y-%m-%d")
    weeks = [(ref_date - timedelta(days=7 * i)).strftime("%Y-%m-%d") for i in range(MOMENTUM_WINDOW_WEEKS - 1, -1, -1)]
    slot_index = {week: i for i, week in enumerate(weeks)}
    cutoff = ref_date - timedelta(days=7 * (MOMENTUM_WINDOW_WEEKS - 1))
    coverage = [False] * MOMENTUM_WINDOW_WEEKS
    counts: dict[str, list[int]] = {}
    seen: set[tuple[str, str, str]] = set()  # (prefix, week, article key)
    for ts, file_rel, prefix in snapshots:
        if ts < cutoff:
            continue  # older than the window — never read
        idx = slot_index[_week_start(ts)]
        coverage[idx] = True
        for raw in _read_file(file_rel):
            article = _normalize_article(raw)
            key = article.get("link") or article.get("url") or article.get("title", "")
            dedup = (prefix, weeks[idx], str(key))
            if not key or dedup in seen:
                continue
            seen.add(dedup)
            text = f"{article.get('title', '')} {article.get('summary', '')}".lower()
            for tech, matcher in _TECH_MATCHERS.items():
                if matcher.search(text):
                    counts.setdefault(tech, [0] * MOMENTUM_WINDOW_WEEKS)[idx] += 1
    return {"weeks": weeks, "counts": counts, "coverage": coverage, "weeks_with_data": sum(coverage)}


def _load_momentum_series(force_refresh: bool = False) -> dict[str, Any]:
    """Load (and cache) the weekly mention series backing the momentum panel."""
    return _MOMENTUM_CACHE.get(_scan_snapshot_mentions, force_refresh=force_refresh)


def compute_momentum(
    weeks: list[str],
    counts: dict[str, list[int]],
    coverage: list[bool] | None = None,
    baseline_weeks: int = MOMENTUM_BASELINE_WEEKS,
    delta_threshold_pct: float = MOMENTUM_DELTA_THRESHOLD_PCT,
    min_baseline: float = MOMENTUM_MIN_BASELINE,
    min_mentions: int = MOMENTUM_MIN_MENTIONS,
) -> list[dict[str, Any]]:
    """Pure TR-F2 core: current-week mentions vs the 4-week moving average.

    Args:
        weeks: Week bucket keys (Monday ISO dates), oldest first; the last one
            is "this week" (the newest week with snapshot data).
        counts: ``{tech: weekly mentions}`` aligned with ``weeks`` — shorter
            lists are zero-padded on the left, longer ones truncated.
        coverage: Which week slots actually have snapshot data. Slots without
            any snapshot are excluded from the baseline mean instead of being
            read as zero, so retention gaps don't deflate every baseline;
            ``None`` treats every slot as covered.
        baseline_weeks: Size of the moving-average window.
        delta_threshold_pct: |delta| % above which a tech rises/falls.
        min_baseline: Minimum baseline mentions/week to judge a % delta.
        min_mentions: Total-window mention floor (noise filter).

    Returns:
        One record per qualifying technology: ``current``, ``baseline``,
        ``delta_pct`` (None for "new" — zero baseline), ``direction``
        (rising/falling/flat/new), ``baseline_weeks`` (covered slots behind the
        mean) and ``window_total``.
    """
    total = len(weeks)
    if total == 0:
        return []
    cov = list(coverage) if coverage is not None and len(coverage) == total else [True] * total
    first_baseline = max(0, total - 1 - baseline_weeks)
    records: list[dict[str, Any]] = []
    for tech, series in counts.items():
        padded = ([0] * (total - len(series)) + list(series))[-total:]
        current = padded[-1]
        baseline_slots = [padded[i] for i in range(first_baseline, total - 1) if cov[i]]
        window_total = sum(padded)
        if window_total < min_mentions:
            continue
        baseline = sum(baseline_slots) / len(baseline_slots) if baseline_slots else 0.0
        if baseline == 0 and current == 0:
            continue
        if baseline == 0:
            direction, delta_pct = "new", None
        else:
            delta_pct = round((current - baseline) / baseline * 100, 1)
            if baseline < min_baseline:
                direction = "flat"  # low-signal baseline: % deltas would be noise
            elif delta_pct >= delta_threshold_pct:
                direction = "rising"
            elif delta_pct <= -delta_threshold_pct:
                direction = "falling"
            else:
                direction = "flat"
        records.append(
            {
                "tech": tech,
                "current": current,
                "baseline": round(baseline, 1),
                "baseline_weeks": len(baseline_slots),
                "delta_pct": delta_pct,
                "direction": direction,
                "window_total": window_total,
            }
        )
    records.sort(key=lambda r: (-r["current"], -r["window_total"], r["tech"]))
    return records


def _momentum_lists(records: list[dict[str, Any]], top_n: int = MOMENTUM_TOP_N) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split momentum records into the ranked Subiendo/Bajando shortlists.

    Risers: brand-new entries first (by current mentions), then biggest % jump.
    Fallers: steepest % drop first.
    """
    risers = [r for r in records if r["direction"] in ("rising", "new")]
    risers.sort(key=lambda r: (0 if r["direction"] == "new" else 1, -(r["delta_pct"] or 0.0), -r["current"]))
    fallers = [r for r in records if r["direction"] == "falling"]
    fallers.sort(key=lambda r: (r["delta_pct"], -r["current"]))
    return risers[:top_n], fallers[:top_n]


def _momentum_row(record: dict[str, Any]) -> html.Li:
    """One momentum row: tech · current vs baseline avg · delta badge."""
    direction = record["direction"]
    if direction == "new":
        delta = dbc.Badge("nuevo", color="info", pill=True, className="ms-2")
    elif direction == "rising":
        delta = dbc.Badge(f"+{record['delta_pct']:.0f}%", color="success", pill=True, className="ms-2")
    else:  # falling — only fallers reach this badge shape
        delta = dbc.Badge(f"{record['delta_pct']:.0f}%", color="danger", pill=True, className="ms-2")
    return html.Li(
        [
            html.Strong(str(record["tech"])),
            html.Small(f" · {record['current']} vs {record['baseline']:.1f} media/sem", className="text-muted"),
            delta,
        ],
        className="mb-1 small",
    )


def _render_momentum_panel(force_refresh: bool = False) -> dbc.Card:
    """Momentum card (spec 13 TR-F2): Subiendo 🔺 / Bajando 🔻 under the radar."""
    series = _load_momentum_series(force_refresh=force_refresh)
    weeks = list(series["weeks"])
    weeks_with_data = int(series["weeks_with_data"])
    if len(weeks) == 0 or weeks_with_data < MOMENTUM_MIN_HISTORY_WEEKS:
        body: list[Any] = [
            dbc.Alert(
                f"Sin historia suficiente: {weeks_with_data} semana(s) de snapshots. El momentum necesita al menos {MOMENTUM_MIN_HISTORY_WEEKS} semanas de histórico (M5).",
                color="light",
                className="small mb-0",
            )
        ]
        footer = "Las capturas fechadas de los ETL del radar alimentan las medias semanales."
    else:
        records = compute_momentum(weeks, series["counts"], series["coverage"])
        risers, fallers = _momentum_lists(records)
        rising_rows: list[Any] = [_momentum_row(r) for r in risers] if risers else [html.Small("Sin subidas destacadas.", className="text-muted")]
        falling_rows: list[Any] = [_momentum_row(r) for r in fallers] if fallers else [html.Small("Sin bajadas destacadas.", className="text-muted")]
        body = [
            dbc.Row(
                [
                    dbc.Col([html.H6("🔺 Subiendo", className="mb-2 text-success"), *rising_rows], width=12, md=6, className="mb-2 mb-md-0"),
                    dbc.Col([html.H6("🔻 Bajando", className="mb-2 text-danger"), *falling_rows], width=12, md=6),
                ],
                className="g-3",
            )
        ]
        footer = (
            f"Semana del {_week_label(weeks[-1])} vs media móvil de {MOMENTUM_BASELINE_WEEKS} semanas · umbral "
            f"±{MOMENTUM_DELTA_THRESHOLD_PCT:.0f}% · {weeks_with_data} de {MOMENTUM_WINDOW_WEEKS} semanas con snapshots."
        )
    return dbc.Card(
        [
            dbc.CardHeader(html.H6("📈 Momentum por tecnología — menciones esta semana vs media 4 semanas", className="mb-0")),
            dbc.CardBody(body),
            dbc.CardFooter(html.Small(footer, className="text-muted")),
        ],
        className="shadow-sm",
    )


def _saved_source(raw: Any, row_label: str, file_label: str) -> str:
    """The source the saved record of an entry of the unified feed carries.

    In this order: the name ``SOURCE_NAMES`` knows for the key the entry carries; else the label of the file it came from,
    without its icon; else the key as it comes. A row badged with a label of its own takes that label instead of the one of
    its file: a release of «Mi stack» names its repository, which says more (``file_label`` is empty for such a row).
    Before, the key came first, and the list of saved items of the Knowledge Garden showed ``azure_blog``, ``phoronix`` and
    ``wired`` where the radar says Azure Blog, Phoronix and Wired.
    """
    if isinstance(raw, str) and raw in SOURCE_NAMES:
        return SOURCE_NAMES[raw]
    return file_label or row_label or (raw if isinstance(raw, str) else "")


def _render_unified_row(article: dict[str, Any], source_label: str, category: str, search_term: str | None, with_save: bool = False, file_label: str = "") -> html.Li:
    """One row of the TR-F3 merged feed: source badge + date + linked title.

    ``with_save`` prepends the shared ⭐ toggle — enabled for the unified
    "🔄 Todos" feed (T-053); the per-source columns render plain rows.
    ``file_label`` is the label of the file the entry came from, without its icon, and empty for a row that carries a
    label of its own: see ``_saved_source``.
    """
    title = article.get("title", "Untitled")
    link = article.get("link") or article.get("url") or "#"
    published = str(article.get("published") or "")[:10]
    highlighted = highlight_segments(title, search_term) if search_term else title
    children: list[Any] = []
    if with_save:
        record = {**article, "source_display_name": article.get("source_display_name") or _saved_source(article.get("source"), source_label, file_label)}
        children.append(saved_items.save_button(record, TECH_RADAR_SAVE_BTN_TYPE, tab="tech_radar", class_name="me-1 p-0 border-0"))
    children.extend(
        [
            dbc.Badge(source_label, color="info", className="me-2", pill=True),
            html.Small(f"{published} · {category}", className="text-muted me-2"),
            html.A(highlighted if isinstance(highlighted, list) else title, href=link, target="_blank", className="text-decoration-none"),
        ]
    )
    return html.Li(children, className="mb-2")


def _render_unified_feed(search_term: str | None = None, source_filter: str = "all", category_filter: str = "all", all_data: dict[str, list[dict[str, Any]]] | None = None) -> html.Div:
    """TR-F3: chronological merge of every radar source with filters."""
    if all_data is None:
        all_data = _load_all_source_data()
    rows: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for source in RADAR_SOURCES:
        if source_filter != "all" and source["key"] != source_filter:
            continue
        if category_filter != "all" and source["category"] != category_filter:
            continue
        for raw in _load_source_data(source, all_data):
            article = _normalize_article(raw)
            if search_term:
                title = str(article.get("title", ""))
                summary = str(article.get("summary") or article.get("description") or "")
                term = search_term.lower()
                if term not in title.lower() and term not in summary.lower():
                    continue
            rows.append((_sortable_date(article), article, source))
    rows.sort(key=lambda r: r[0], reverse=True)

    if not rows:
        return dbc.Alert("Nada que mostrar con estos filtros.", color="info", className="mt-3")

    items = html.Ul(
        [_render_unified_row(article, _row_label(article, source), source["category"], search_term, with_save=True, file_label=_file_label(article, source)) for _, article, source in rows[:MAX_UNIFIED_ITEMS]],
        className="mb-0",
    )
    return html.Div(
        [
            html.Small(f"{len(rows)} artículos ({min(len(rows), MAX_UNIFIED_ITEMS)} mostrados) — todas las fuentes, orden cronológico.", className="text-muted d-block mb-2"),
            items,
        ]
    )


def _row_label(article: dict[str, Any], source: dict[str, Any]) -> str:
    """Badge label for a unified-feed row.

    Sources may opt into a per-item label field (``per_item_label``) — the
    "Mi stack" source badges each row with its release's ``repo`` name so
    n8n/Immich/Jellyfin updates are distinguishable in the merged feed.
    """
    field = source.get("per_item_label")
    if field and article.get(field):
        return str(article[field])
    return source["label"]


def _file_label(article: dict[str, Any], source: dict[str, Any]) -> str:
    """The label of the file of a unified-feed row without its icon; empty where the row is badged with a label of its own."""
    field = source.get("per_item_label")
    return "" if field and article.get(field) else source["label"].split(" ", 1)[-1]


def _unified_source_options() -> list[dict[str, str]]:
    """Dropdown options for the TR-F3 source filter."""
    return [{"label": "📋 Todas las fuentes", "value": "all"}, *[{"label": s["label"], "value": s["key"]} for s in RADAR_SOURCES]]


def _unified_category_options() -> list[dict[str, str]]:
    """Dropdown options for the TR-F3 category filter (distinct RADAR_SOURCES categories).

    ``all`` comes first, as in the source filter: the layout starts the dropdown on it, and since the dropdown
    cannot be cleared it is also the only way back to the whole feed.
    """
    categories = sorted({s["category"] for s in RADAR_SOURCES})
    return [{"label": "🏷️ Todas las categorías", "value": "all"}, *[{"label": f"🏷️ {c}", "value": c} for c in categories]]


def render_tech_radar_tab() -> html.Div:
    """Render the Technology Radar tab: unified feed (TR-F3) + per-source columns."""
    search = create_search_input("tech-radar-search", placeholder="Buscar en el radar…", clear_button=True)
    refresh = create_refresh_button("tech-radar")

    # Build a responsive grid of source sections ("Por fuente"); sources with
    # ``own_tab`` render their column on their dedicated subtab instead — the
    # controller callback still owns every tech-radar-col-* output id.
    source_cols = [dbc.Col(_render_source_section(source), id=f"tech-radar-col-{source['key']}", width=12, lg=6, xl=3, className="mb-3") for source in RADAR_SOURCES if not source.get("own_tab")]
    stack_sources = [source for source in RADAR_SOURCES if source.get("own_tab")]

    return html.Div(
        [
            html.Div(
                [
                    html.H3(
                        [icon("satellite-dish", "me-2 text-primary"), "Technology Radar"],
                        className="mb-1",
                    ),
                    html.P(
                        "Últimas tendencias y novedades sobre cloud, IA generativa, inteligencia artificial y self-hosting.",
                        className="text-muted mb-3",
                        style={"fontSize": "0.9rem"},
                    ),
                ]
            ),
            dbc.Row(
                [
                    dbc.Col(search, width="auto", className="flex-grow-1"),
                    dbc.Col(refresh, width="auto", className="align-self-end pb-1"),
                ],
                className="g-2",
            ),
            dbc.Tabs(
                [
                    dbc.Tab(
                        [
                            _render_radar_plot(),
                            # TR-F2 (spec 13): momentum lists sit right under the radar plot.
                            html.Div(id="tech-radar-momentum", children=_render_momentum_panel()),
                            dbc.Row(
                                [
                                    # T-316: the menu of a dcc.Dropdown is capped by the component itself (200 px, or the window less
                                    # 100) and scrolls inside; the 960 px of 2026-12-01 was the list it holds, not the menu. Its texts
                                    # come in Spanish (DROPDOWN_LABELS): the search box, the buttons that clear, and the empty result.
                                    dbc.Col(
                                        dcc.Dropdown(id="tech-radar-source-filter", options=_unified_source_options(), value="all", clearable=False, placeholder="Fuente…", labels=DROPDOWN_LABELS),
                                        width=12,
                                        md=4,
                                    ),
                                    # The value must be one of the options: a dropdown resets any other value
                                    # right after mounting, and that runs the controller a second time (T-179).
                                    dbc.Col(
                                        dcc.Dropdown(id="tech-radar-category-filter", options=_unified_category_options(), value="all", clearable=False, placeholder="Categoría…", labels=DROPDOWN_LABELS),
                                        width=12,
                                        md=4,
                                    ),
                                ],
                                className="mb-1 mt-2",
                            ),
                            html.Div(id="tech-radar-unified-feed", children=_render_unified_feed()),
                        ],
                        label="🔄 Todos",
                        tab_id="tech-radar-tab-all",
                    ),
                    dbc.Tab(
                        html.Div(dbc.Row(source_cols, className="mt-2")),
                        label="🗂️ Por fuente",
                        tab_id="tech-radar-tab-sources",
                    ),
                    # TR-F4: releases of the self-hosted stack ("Mi stack").
                    dbc.Tab(
                        html.Div(
                            [
                                dbc.Row(
                                    dbc.Col(_render_source_section(source), id=f"tech-radar-col-{source['key']}", width=12, lg=8, className="mb-3"),
                                    className="mt-2",
                                )
                                for source in stack_sources
                            ]
                        ),
                        label="🧮 Mi stack",
                        tab_id="tech-radar-tab-stack",
                    ),
                ],
                id="tech-radar-view-tabs",
                active_tab="tech-radar-tab-all",
            ),
        ]
    )


# The props that carry the value of the controller's two filter dropdowns.
_FILTER_PROPS = frozenset({"tech-radar-source-filter.value", "tech-radar-category-filter.value"})


def _filters_reset_on_mount(triggered: list[dict[str, Any]]) -> bool:
    """Whether all that changed is filter dropdowns that lost their value as they mounted.

    Neither dropdown can be cleared, so ``None`` is never a choice of the user's: it is a dropdown resetting
    itself right after mounting because the layout gave it a value missing from its options. That is a prop
    update like any other, which ``prevent_initial_call`` does not cover, and the layout on screen already
    shows the unfiltered feed, so there is nothing to repaint (T-179).
    """
    return bool(triggered) and all(str(entry.get("prop_id")) in _FILTER_PROPS and entry.get("value") is None for entry in triggered)


def register_tech_radar_callbacks(app):
    """Register callbacks for the Technology Radar tab."""

    @app.callback(
        [Output(f"tech-radar-col-{source['key']}", "children") for source in RADAR_SOURCES]
        + [Output("tech-radar-plot", "figure"), Output("tech-radar-unified-feed", "children"), Output("tech-radar-momentum", "children")],
        [
            Input("tech-radar-search", "value"),
            Input({"type": "tech-radar-refresh", "tab": ALL}, "n_clicks"),
            Input("tech-radar-source-filter", "value"),
            Input("tech-radar-category-filter", "value"),
        ],
        prevent_initial_call=True,
    )
    def update_radar(search_term, refresh_clicks, source_filter, category_filter):
        """Single controller (spec 15 pattern) for search, filters and refresh.

        Search filters the per-source columns; the source/category dropdowns
        drive the TR-F3 unified feed; the TR-F2 momentum panel sits under the
        radar plot; a refresh click bypasses the TTL caches and re-renders
        everything. The layout already draws all of it for the default view,
        which is why a call that only shows a filter losing its value paints
        nothing.
        """
        if _filters_reset_on_mount(dash.ctx.triggered):
            raise PreventUpdate
        try:
            is_refresh = dash.callback_context.triggered_id and getattr(dash.callback_context.triggered_id, "get", lambda _k: None)("type") == "tech-radar-refresh"
            all_data = _load_all_source_data(force_refresh=bool(is_refresh))
            term = (search_term or "").strip() or None
            sections = [_render_source_section(source, search_term=term, all_data=all_data) for source in RADAR_SOURCES]
            figure = _build_radar_figure(_extract_tech_mentions(all_data))
            feed = _render_unified_feed(
                search_term=term,
                source_filter=source_filter or "all",
                category_filter=category_filter or "all",
                all_data=all_data,
            )
            momentum = _render_momentum_panel(force_refresh=bool(is_refresh))
            return sections + [figure, feed, momentum]
        except Exception as e:
            logger.error(f"Error in tech radar update: {error_text(e)}")
            return [[dbc.Alert(f"Error searching: {error_text(e)}", color="danger")] for _ in RADAR_SOURCES] + [dash.no_update, dash.no_update, dash.no_update]

    @app.callback(
        Output("tech-radar-search", "value", allow_duplicate=True),
        Input("tech-radar-search-clear", "n_clicks"),
        prevent_initial_call=True,
    )
    def clear_radar_search(n_clicks):
        """Clear the search input."""
        if n_clicks:
            return ""
        return dash.no_update

    # ⭐ Save/unsave toggles for the unified "🔄 Todos" feed rows (T-053):
    # pattern-matching callback on the star buttons only; targets new outputs
    # so the radar controller above is untouched.
    saved_items.register_save_toggle_callback(app, TECH_RADAR_SAVE_BTN_TYPE)
