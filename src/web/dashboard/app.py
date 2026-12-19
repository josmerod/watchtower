import hashlib
import os
import re
import sys
import threading
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output, dcc, html
from dash.exceptions import CallbackException, PreventUpdate
from flask import abort, jsonify, redirect, request

from src.web.dashboard.components.arxiv_research_tab import (
    register_arxiv_callbacks,
    render_arxiv_research_tab,
)
from src.web.dashboard.components.benchmarks_tab import (
    register_benchmarks_callbacks,
    render_benchmarks_tab,
)
from src.web.dashboard.components.changelog_modal import (
    register_changelog_callbacks,
    render_changelog_elements,
)
from src.web.dashboard.components.cinema_tab import register_cinema_callbacks, render_cinema_tab
from src.web.dashboard.components.courses_tab import (
    register_courses_callbacks,
    render_courses_tab,
)
from src.web.dashboard.components.digest_tab import (
    register_digest_callbacks,
    render_digest_tab,
)
from src.web.dashboard.components.feeds_tab import register_feeds_callbacks, render_feeds_tab
from src.web.dashboard.components.fourchan_tab import (
    register_fourchan_callbacks,
    render_fourchan_tab,
)
from src.web.dashboard.components.games_tab import register_games_callbacks, render_games_tab
from src.web.dashboard.components.knowledge_garden_tab import (
    register_knowledge_garden_callbacks,
    render_knowledge_garden_tab,
)
from src.web.dashboard.components.markets_tab import register_markets_callbacks, render_markets_tab
from src.web.dashboard.components.metrics_tab import (
    register_metrics_callbacks,
    render_metrics_tab,
)
from src.web.dashboard.components.news_tab import (
    register_news_search_callbacks,
    render_news_tab,
)
from src.web.dashboard.components.notifications_tab import (
    register_notifications_callbacks,
    render_notifications_tab,
)
from src.web.dashboard.components.price_watch_tab import (
    register_price_watch_callbacks,
    render_price_watch_tab,
)
from src.web.dashboard.components.scavenging_tab import (
    register_scavenging_callbacks,
    render_scavenging_tab,
)
from src.web.dashboard.components.security_tab import register_security_callbacks, render_security_tab
from src.web.dashboard.components.shortcuts_tab import get_shortcuts_data, register_shortcuts_callbacks
from src.web.dashboard.components.skills_mcp_tab import register_skills_mcp_callbacks, render_skills_mcp_tab


def _palette_shortcuts_json() -> str:
    """Serialize shortcuts for the Ctrl/Cmd+K palette (name/url/category)."""
    import json as _json

    try:
        data = get_shortcuts_data() or {}
        records = []
        for category, entries in (data or {}).items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if isinstance(entry, dict) and entry.get("url"):
                    records.append({"name": str(entry.get("name", ""))[:80], "url": entry["url"], "category": str(category)[:30]})
        return _json.dumps(records[:300], ensure_ascii=False)
    except Exception:
        return "[]"


from src.exceptions.base import error_frames, error_text

# Removed notifications tab import as per UI cleanup
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.loading import loading_zone
from src.web.dashboard.components.spanish_public_aid_tab import (
    register_spanish_aid_callbacks,
    render_spanish_public_aid_tab,
)
from src.web.dashboard.components.tech_radar_tab import (
    register_tech_radar_callbacks,
    render_tech_radar_tab,
)
from src.web.dashboard.components.valencia_events_new_tab import (
    register_valencia_events_callbacks,
    render_valencia_events_tab,
)
from src.web.dashboard.components.videos_tab import (
    register_video_callbacks,
    render_videos_tab,
)
from src.web.dashboard.health_monitor import HealthMonitor
from src.web.dashboard.visibility import hidden_tabs

# The API lives on its own hostname (T-121): the «Abrir la API» button, the docs page, the palette's meta tag and
# the /api-docs redirect all read it here.
PUBLIC_API_BASE = "https://watchtower-api.josmerod.es"

# No external scripts needed — dbc handles Bootstrap behavior via React.
# SortableJS removed (drag-drop modal was deleted). Bootstrap JS CDN removed (redundant with dbc).

# Initialize the Dash application with Bootstrap styling
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
    suppress_callback_exceptions=True,
    # The index links both sheets itself, each once: the final one by hand since T-205, the one of the Videos tab since T-239.
    assets_ignore=r"(zz_visual_refresh|videos)\.css$",
)

# Set app title for browser tab and configure metadata
app.title = "Watchtower Dashboard"


def _asset_version(path: Path) -> str:
    """Token for an asset's URL that follows what the file holds (T-205).

    A browser keeps its copy of a stylesheet under the URL it came from, so a token that changes with the content makes it ask again.
    Dash puts the file's modification time on the links it lists itself; here the token is cut from the bytes, which a test can pin.
    """
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def _code_fingerprint() -> str:
    """Token that follows the code the dashboard runs on (T-191).

    A page keeps the layout and the callbacks it was loaded with: after a deploy, a tab left open asks for callbacks that no longer exist and answers
    nothing until someone reloads it. The page carries this token in a meta tag and ``/layout-build`` serves the one of the process, so a hidden,
    idle page that sees them differ reloads itself (``changelog_state.js``). It is cut from every module, script and stylesheet under ``src/``: from
    the content and not from the modification time, so that two processes of one deploy agree.
    """
    root = Path(__file__).resolve().parents[2]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".js", ".css"}:
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


_LAYOUT_BUILD = _code_fingerprint()


# Add meta tags for better branding
app.index_string = (
    """
<!DOCTYPE html>
<html lang="es">
    <head>
        {%metas%}
        <meta name="wt-layout-build" content="{layout_build}">
        <!-- The hostname of the API (T-121): the search palette reads it, because on the public dashboard a relative
             /api path is answered by the dashboard itself, with HTML. -->
        <meta name="wt-api-base" content="{api_base}">
        <title>Watchtower Dashboard</title>
        <meta name="description" content="Watchtower: datos frescos, ofertas, investigación, eventos, benchmarks y salud de los ETL en un solo panel.">
        <link rel="icon" type="image/svg+xml" href="/assets/watchtower_icon.svg">
        {%css%}
        <!-- The sheet of the Videos tab (T-239): out of the automatic list too, linked here with a token cut from its bytes, after Dash's
             own sheets and before the final one, which must still win by order. -->
        <link rel="stylesheet" href="/assets/css/videos.css?v={videos_version}">
        <!-- Final visual overrides: must load after Dash auto-assets and legacy mobile CSS. The sheet stays out of the
             automatic list above (assets_ignore) and this is its only link: loaded twice, the page fetched two copies. -->
        <link rel="stylesheet" href="/assets/zz_visual_refresh.css?v={visual_refresh_version}">
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            {%renderer%}
        </footer>
    </body>
</html>
""".replace(
        "{visual_refresh_version}",
        _asset_version(Path(app.config.assets_folder, "zz_visual_refresh.css")),
    )
    .replace(
        "{videos_version}",
        _asset_version(Path(app.config.assets_folder, "css", "videos.css")),
    )
    .replace(
        "{layout_build}",
        _LAYOUT_BUILD,
    )
    .replace(
        "{api_base}",
        PUBLIC_API_BASE,
    )
)

# The tabs of the navigation bar, in order. The bar is rebuilt per request: the private ones are left out when the
# request comes through the public hostname (T-251, ``visibility.hidden_tabs``).
_NAV_TABS: list[dbc.Tab] = [
    dbc.Tab(label="News", tab_id="tab-news"),
    # T-131 (2026-11-30): Hacker News, Indie Hackers, Medium, the Kagi feeds and Podcasts
    dbc.Tab(label="Feeds", tab_id="tab-feeds"),
    # Shortcuts tab hidden (user feedback 2026-08-27: "descartaría
    # la tab de shortcuts, por el momento"). Code, callbacks and
    # the Ctrl+K command palette stay — re-adding is a 2-line change
    # (nav dbc.Tab + _TAB_RENDERERS entry).
    dbc.Tab(label="🌱 Knowledge Garden", tab_id="tab-knowledge-garden"),
    # Open Source moved to Knowledge Garden subtab
    dbc.Tab(label="Videos", tab_id="tab-videos"),
    # Removed Intelligence and AI Research tabs as per cleanup
    dbc.Tab(label="Learning", tab_id="tab-courses"),
    dbc.Tab(label="4chan Generals", tab_id="tab-4chan"),
    # T-148 (2026-11-30): Product Hunt and what was the Deals tab are subtabs of it now
    dbc.Tab(label="Shopping + Scavenging", tab_id="tab-scavenging"),
    dbc.Tab(label="Valencia Events", tab_id="tab-valencia"),
    dbc.Tab(label="🎬 Cine", tab_id="tab-cinema"),
    dbc.Tab(label="🏛️ Ayudas Públicas", tab_id="tab-spanish-aid"),
    dbc.Tab(label="📄 ArXiv Research", tab_id="tab-arxiv-research"),
    dbc.Tab(label="🏆 Benchmarks", tab_id="tab-benchmarks"),
    dbc.Tab(label="📈 Markets", tab_id="tab-markets"),
    dbc.Tab(label="🛡️ Security", tab_id="tab-security"),
    dbc.Tab(label="🛰️ Tech Radar", tab_id="tab-tech-radar"),
    # T-141 (2026-12-01): the rankings of skills.sh, Linkly, Smithery, mcp.so, GitHub MCP and artifacta
    dbc.Tab(label="🧩 Skills & MCPs", tab_id="tab-skills-mcp"),
    dbc.Tab(label="🎮 Games", tab_id="tab-games"),
    dbc.Tab(label="🏷️ Precios", tab_id="tab-price-watch"),
    dbc.Tab(label="🔔 Notifications", tab_id="tab-notifications"),
    dbc.Tab(label="📊 Metrics", tab_id="tab-metrics"),
    dbc.Tab(label="📅 Digest", tab_id="tab-digest"),
]


def _hero() -> dbc.Row:
    """The title, its three links, and the 🆕 modal of the changelog of the build in front.

    Built with the page, like the bar, and not once at import: the modal reads ``changelog.json`` here, and a
    missing one is logged once per page instead of once per start (T-322).
    """
    return dbc.Row(
        dbc.Col(
            html.Div(
                [
                    html.Div(
                        [
                            html.Div("Inteligencia en tiempo real", className="dashboard-eyebrow"),
                            html.H1("Watchtower Dashboard", className="dashboard-header-title"),
                            html.P(
                                "Datos frescos, ofertas, investigación, eventos, benchmarks y salud de los ETL en un solo sitio.",
                                className="dashboard-subtitle",
                            ),
                        ],
                        className="dashboard-hero-copy",
                    ),
                    html.Div(
                        [
                            html.A("Abrir la API", href=f"{PUBLIC_API_BASE}/docs", className="btn btn-primary", target="_blank"),
                            html.A("Documentación", href="/docs", className="btn btn-outline-light", target="_self"),
                            html.A("Salud (JSON)", href="/health", className="btn btn-outline-light", target="_self"),
                            *render_changelog_elements(),
                        ],
                        className="dashboard-hero-actions",
                    ),
                ],
                className="dashboard-hero d-flex flex-column flex-lg-row justify-content-between align-items-lg-end gap-4",
            ),
            width=12,
        ),
        className="dashboard-shell",
    )


# The rest of the page, the same for every request. Nothing here reads a file: the two that do, the shortcuts of
# the palette and the changelog of the header, are read in ``_serve_layout`` (T-322).
_STATIC_LAYOUT: list = [
    # Operational summary and content
    # The interval is off while the strip is collapsed (T-330): its cards are read when the strip opens.
    dcc.Interval(id="ops-summary-refresh", interval=300000, n_intervals=0, disabled=True),
    # Operational summary collapsed by default (user feedback 2026-08-27:
    # no need to see it all the time) — toggle with the button above it
    html.Div(
        [
            html.Button(
                [icon("chevron-right", "me-1", id="ops-summary-caret"), " Estado del sistema"],
                id="ops-summary-toggle",
                className="btn btn-sm btn-outline-secondary mb-2",
                n_clicks=0,
            ),
            dbc.Collapse(
                html.Div(id="ops-summary-cards", className="ops-summary-row"),
                id="ops-summary-collapse",
                is_open=False,
            ),
        ]
    ),
    # Dashboard content area
    html.Div(id="dashboard-content", className="dashboard-content"),
]


def _nav_tabs() -> list[dbc.Tab]:
    """The tabs of the bar for the request being served: the private ones stay out of the public page (T-251)."""
    hidden = hidden_tabs()
    return [tab for tab in _NAV_TABS if tab.tab_id not in hidden]


def _serve_layout() -> dbc.Container:
    """The page, drawn on each request: the navigation bar depends on the name the dashboard was asked under.

    The bar, the shortcuts of the palette and the changelog of the header are read here, and the rest is shared
    (``_STATIC_LAYOUT``). Outside a request — a test that walks the layout — every tab is there.
    """
    return dbc.Container(
        [
            # Hidden shortcuts payload for the Ctrl/Cmd+K command palette (see assets/js/command_palette.js):
            # read with the page, so a shortcut saved in this session shows after a reload (T-322).
            html.Div(_palette_shortcuts_json(), id="palette-data", style={"display": "none"}),
            _hero(),
            *_STATIC_LAYOUT,
            # Navigation tabs
            dbc.Row(
                dbc.Col(
                    dbc.Tabs(
                        id="dashboard-tabs",
                        active_tab="tab-news",  # Set a default active tab
                        className="desktop-nav-tabs",
                        children=_nav_tabs(),
                    )
                )
            ),
            # Dynamic tab content container. With the spinner over the tab before while the new one is drawn (T-521): the id
            # stays on the inner div, where the scripts of the tabs observe their content.
            dbc.Row(dbc.Col(loading_zone(html.Div(id="tab-content", className="mt-3")))),
            # Hidden trigger for dynamic tab generation
            html.Div(
                [
                    html.Button(
                        "Actualizar pestañas",
                        id="dynamic-tab-trigger-0",
                        n_clicks=0,
                        style={"display": "none"},
                    ),
                ],
                id="dynamic-tab-trigger-container",
                style={"display": "none"},
            ),
        ],
        fluid=True,
    )


# Main layout with Tabs
app.layout = _serve_layout

# Expose enhanced health/metrics endpoints
server = app.server

logger = get_logger(__name__)

# Initialize health monitor
health_monitor = HealthMonitor()


WATCHTOWER_DOCS_HTML = """<!doctype html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Documentación de Watchtower</title>
  <meta name="description" content="Documentación pública de Watchtower, la plataforma de agregación de datos y monitorización.">
  <link rel="icon" type="image/svg+xml" href="/assets/watchtower_icon.svg">
  <style>
    :root {
      color-scheme: dark;
      --bg: #08111f;
      --panel: #101b2d;
      --panel-2: #0c1626;
      --text: #ecf3ff;
      --muted: #a7b4c7;
      --accent: #69d2ff;
      --accent-2: #98f5c4;
      --border: rgba(255,255,255,.12);
      --code: #07101d;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: radial-gradient(circle at top left, #183154 0, var(--bg) 40%, #050912 100%);
      color: var(--text);
      line-height: 1.6;
    }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
    .wrap { max-width: 1120px; margin: 0 auto; padding: 40px 22px 64px; }
    header { padding: 44px 0 30px; border-bottom: 1px solid var(--border); }
    .eyebrow { color: var(--accent-2); text-transform: uppercase; letter-spacing: .14em; font-size: .78rem; font-weight: 700; }
    h1 { font-size: clamp(2.2rem, 6vw, 4.6rem); line-height: 1; margin: 10px 0 18px; }
    h2 { margin-top: 42px; padding-top: 10px; font-size: 1.8rem; }
    h3 { margin-top: 28px; color: var(--accent-2); }
    p, li { color: var(--muted); }
    .lead { max-width: 820px; font-size: 1.15rem; color: #d8e5f8; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; margin: 24px 0; }
    .card { background: linear-gradient(180deg, var(--panel), var(--panel-2)); border: 1px solid var(--border); border-radius: 18px; padding: 20px; box-shadow: 0 18px 40px rgba(0,0,0,.24); }
    .card strong { display: block; color: var(--text); margin-bottom: 6px; }
    .pillrow { display: flex; flex-wrap: wrap; gap: 10px; margin: 22px 0; }
    .pill { border: 1px solid var(--border); border-radius: 999px; padding: 8px 12px; color: #dce9fb; background: rgba(255,255,255,.05); }
    code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace; }
    code { background: rgba(105,210,255,.12); color: #dff6ff; padding: 2px 6px; border-radius: 7px; }
    pre { background: var(--code); border: 1px solid var(--border); border-radius: 14px; padding: 16px; overflow-x: auto; color: #dce9fb; }
    table { width: 100%; border-collapse: collapse; overflow: hidden; border-radius: 14px; border: 1px solid var(--border); }
    th, td { padding: 12px 14px; border-bottom: 1px solid var(--border); text-align: left; vertical-align: top; }
    th { color: var(--text); background: rgba(255,255,255,.06); }
    td { color: var(--muted); }
    .actions { display: flex; flex-wrap: wrap; gap: 12px; margin: 28px 0; }
    .button { display: inline-block; padding: 11px 16px; border-radius: 12px; border: 1px solid var(--border); background: rgba(105,210,255,.14); color: var(--text); font-weight: 700; }
    .button.secondary { background: rgba(255,255,255,.06); }
    .note { border-left: 4px solid var(--accent-2); background: rgba(152,245,196,.08); padding: 14px 16px; border-radius: 12px; }
    footer { margin-top: 52px; padding-top: 24px; border-top: 1px solid var(--border); color: var(--muted); }
  </style>
</head>
<body>
  <main class="wrap">
    <header>
      <div class="eyebrow">Documentación pública de Watchtower</div>
      <h1>Agregación de datos, monitorización y fuentes de inteligencia.</h1>
      <p class="lead">Watchtower recoge datos de fuentes públicas, los normaliza en fuentes por categorías, ofrece una API JSON y dibuja un panel para consultar noticias, ofertas, cursos, investigación, eventos, ayudas públicas, benchmarks y más.</p>
      <div class="actions">
        <a class="button" href="/">Abrir el panel</a>
        <a class="button secondary" href="{api_base}/docs">Documentación interactiva de la API</a>
        <a class="button secondary" href="{api_base}/api/v1/sources">Lista de fuentes en JSON</a>
      </div>
    </header>

    <section>
      <h2>Puntos de acceso públicos</h2>
      <div class="grid">
        <div class="card"><strong>Panel</strong><a href="https://watchtower.josmerod.es">watchtower.josmerod.es</a><p>El panel, con una pestaña por cada área de contenido.</p></div>
        <div class="card"><strong>API</strong><a href="{api_base}">watchtower-api.josmerod.es</a><p>Servicio FastAPI que sirve las fuentes normalizadas en JSON.</p></div>
        <div class="card"><strong>Salud</strong><a href="/health">/health</a><p>Estado del panel. El de la API está en <code>{api_base}/health</code>.</p></div>
        <div class="card"><strong>Métricas</strong><a href="/metrics">/metrics</a><p>Métricas de los ETL y de las fuentes que da el panel, cuando las hay.</p></div>
      </div>
    </section>

    <section>
      <h2>Cómo funciona</h2>
      <ol>
        <li><strong>Los ETL corren según un plan.</strong> Cada script lee feeds, API y páginas públicas, y escribe JSON normalizado en las carpetas de datos de Watchtower.</li>
        <li><strong>La API sirve las fuentes por categorías.</strong> FastAPI lee los ficheros generados y los ofrece bajo <code>/api/v1/*</code>.</li>
        <li><strong>El panel pinta los mismos datos.</strong> La interfaz agrupa las fuentes en pestañas y añade búsqueda, filtros y vistas en tabla.</li>
        <li><strong>Los cron de Hermes consumen la API.</strong> Los resúmenes diario y semanal leen del host de la API, no del del panel.</li>
      </ol>
      <p class="note"><strong>Importante:</strong> el host del panel y el de la API están separados a propósito. Usa <code>watchtower.josmerod.es</code> para las personas y <code>watchtower-api.josmerod.es</code> para las integraciones.</p>
    </section>

    <section>
      <h2>Primeros pasos con la API</h2>
      <pre><code># Salud
curl -s {api_base}/health

# La última noticia
curl -s "{api_base}/api/v1/news?limit=1"

# Las claves de fuente disponibles, por categoría
curl -s {api_base}/api/v1/sources

# Filtrar una categoría por fuente
curl -s "{api_base}/api/v1/news?source=hackernews&amp;limit=5"</code></pre>
    </section>

    <section>
      <h2>Rutas principales de la API</h2>
      <table>
        <thead><tr><th>Ruta</th><th>Sirve para</th><th>Parámetros</th></tr></thead>
        <tbody>
          <tr><td><code>/api/v1/news</code></td><td>Feeds de tecnología y noticias como Hacker News, TechCrunch, Ben's Bites, Product Hunt y fuentes parecidas.</td><td><code>limit</code>, <code>source</code></td></tr>
          <tr><td><code>/api/v1/knowledge-garden</code></td><td>Elementos de conocimiento que duran más: descubrimientos de código abierto, referencias y material de aprendizaje. Las fuentes juntas pasan de <code>limit</code>: sigue con <code>offset</code> hasta que una página salga más corta.</td><td><code>limit</code>, <code>offset</code>, <code>source</code></td></tr>
          <tr><td><code>/api/v1/games</code></td><td>Ofertas de juegos y oportunidades gratis o con descuento.</td><td><code>limit</code>, <code>source</code></td></tr>
          <tr><td><code>/api/v1/markets</code></td><td>Cotizaciones de criptomonedas (instantánea de CoinGecko) para automatizar carteras.</td><td><code>limit</code></td></tr>
          <tr><td><code>/api/v1/radar</code></td><td>Fuente única del radar tecnológico con las 23 fuentes, la más reciente primero.</td><td><code>limit</code></td></tr>
          <tr><td><code>/api/v1/freshness</code></td><td>Resumen de frescura de los datos y una lista de comodidad, <code>stale_sources</code>.</td><td>Ninguno</td></tr>
          <tr><td><code>/api/v1/digest</code></td><td>Resumen semanal: términos calientes, picks del radar y los que más suben.</td><td>Ninguno</td></tr>
          <tr><td><code>/api/v1/security/kev</code></td><td>CVE que se explotan activamente (CISA KEV) y sus coincidencias con mi stack autoalojado.</td><td><code>limit</code></td></tr>
          <tr><td><code>/api/v1/valencia/events</code></td><td>Eventos de València para automatizar calendarios: una ventana de próximos días o un rango de fechas, y una categoría.</td><td><code>days</code>, <code>from</code>, <code>to</code>, <code>category</code>, <code>limit</code></td></tr>
          <tr><td><code>/api/v1/benchmarks</code></td><td>Datos de benchmarks de programación con IA.</td><td><code>source</code></td></tr>
          <tr><td><code>/api/v1/sources</code></td><td>Lista legible por máquina de las claves de fuente disponibles para filtrar.</td><td>Ninguno</td></tr>
        </tbody>
      </table>
      <p>La referencia completa de OpenAPI/Swagger está en <a href="{api_base}/docs">watchtower-api.josmerod.es/docs</a>.</p>
    </section>

    <section>
      <h2>Modelo de frescura y caducidad</h2>
      <p>La frescura de los datos de Watchtower depende de la fuente de cada ETL. La mayoría se renueva con el planificador; las fuentes que necesitan un navegador pueden fallar si cambian los binarios de Playwright o el acceso al sitio. La API puede estar sana mientras una fuente está caducada, así que comprueba la frescura fuente por fuente en lugar de tomar la salud como una señal completa de la calidad de los datos.</p>
      <div class="pillrow">
        <span class="pill">API arriba ≠ todas las fuentes frescas</span>
        <span class="pill">Mira las marcas de tiempo de los elementos</span>
        <span class="pill">Consulta <code>/api/v1/sources</code></span>
        <span class="pill">Usa <code>/metrics</code> del panel al depurar</span>
      </div>
    </section>

    <section>
      <h2>Patrón de integración habitual</h2>
      <pre><code>import requests

base = "{api_base}/api/v1"
items = requests.get(f"{base}/news", params={"limit": 10}, timeout=20).json()
for item in items:
    print(item["published_at"], item["source"], item["title"])</code></pre>
    </section>

    <footer>
      <p>La documentación de Watchtower la sirve el propio panel en <code>/docs</code>. La documentación OpenAPI de la API la sirve la API en <code>watchtower-api.josmerod.es/docs</code>.</p>
    </footer>
  </main>
</body>
</html>
""".replace(
    "{api_base}",
    PUBLIC_API_BASE,
)


@server.route("/docs")
@server.route("/docs/")
def docs():
    """Documentación pública de Watchtower, en español (T-248); texto fijo, sin plantilla."""
    return WATCHTOWER_DOCS_HTML


_SRC_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) + os.sep


def _raised_by_one_of_our_callbacks(error: BaseException) -> bool:
    """Whether the error went through a module under ``src/``: a callback of ours raised it, not Dash."""
    traceback = error.__traceback__
    while traceback is not None:
        if os.path.abspath(traceback.tb_frame.f_code.co_filename).startswith(_SRC_DIR):
            return True
        traceback = traceback.tb_next
    return False


CLIENT_TEXT_LIMIT = 200
# Every character str.splitlines() cuts at: each of them ended the line of the log when the page sent one.
_LINE_BREAK = re.compile(r"[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


def _cut_client_text(value: object, limit: int = CLIENT_TEXT_LIMIT) -> str:
    """What the page sent in one key of a request, as text of at most ``limit`` characters; a longer one keeps its start and ends with "…" (T-452).

    A string is its own text; anything else (``outputs`` is an object or a list) is written as Python prints it, so that a long
    string nested in it is cut with it. A line break is written as its escape (``\\n``): the text is the client's, and a raw one
    cut the line of the log in two, where the second half passed for a line of its own.
    """
    text = value if isinstance(value, str) else str(value)
    text = _LINE_BREAK.sub(lambda found: found.group().encode("unicode_escape").decode("ascii"), text)
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


@server.errorhandler(CallbackException)
@server.errorhandler(KeyError)
@server.errorhandler(IndexError)
def callback_request_refused(error: Exception):
    """Answer 204 with one line when Dash refuses a callback request before any callback runs (T-175).

    Production logged these as tracebacks: three on 2026-11-26 22:49 with ``KeyError: 'id'`` (a request whose
    outputs came empty; cause not found) and one on 2026-11-27 11:09, twenty minutes after a deploy, with
    ``Inputs do not match callback definition``: a tab left open across the deploy asks for the callbacks it was
    loaded with. Such a tab can also send fewer inputs than the callback now declares, which raises ``IndexError``
    inside Dash. Either way the page gets from a 204 what it got from a 500, nothing, and the line says what the
    request asked for. An error a callback of ours raised keeps its traceback, and elsewhere the error is not
    ours to answer: both go back to Flask. So does every other error (T-451): the 204 is for the three classes
    Dash raises before any callback of ours runs, ``CallbackException``, ``KeyError`` and ``IndexError``, and for
    nothing beneath them. After a callback of ours ran, Dash raises subclasses of ``CallbackException`` about what
    it returned (``InvalidCallbackReturnValue`` and the three schema errors), with the value in their message: a
    bug of ours, which keeps its 500 and its traceback. The line says of the error what ``error_text`` keeps
    (T-410, T-422). What the page sent is written cut to 200 characters (T-452): the two keys it is asked
    by, and the error's text too, because Dash's message for a callback it does not have quotes the output
    the page asked for.
    """
    if request.path != "/_dash-update-component" or _raised_by_one_of_our_callbacks(error):
        raise error
    if type(error) not in (CallbackException, KeyError, IndexError):  # the class exactly: a subclass is raised after a callback of ours ran
        raise error
    asked = request.get_json(silent=True) or {}
    logger.warning(
        "Dash refused a callback request: %s. The page that sent it may date from before the last deploy, which asks for callbacks that changed: reload it. It asked for output=%s; outputs=%s.",
        _cut_client_text(error_text(error)),
        _cut_client_text(asked.get("output")),
        _cut_client_text(asked.get("outputs")),
    )
    return "", 204


# --- Slow renders (T-180) -------------------------------------------------------------------------------
# On 2026-11-27 two tab renders took 4.3 s in production and nothing could say why: the log held a loader's two lines
# 4 s apart, no more. A whole cycle watched on 2026-12-01 (97 renders, the host sampled every 2 s) did not reproduce
# it, so the dashboard keeps watch itself. A callback request still running after SLOW_RENDER_SECONDS gets the stacks of
# every thread written to the log while it runs (that is what a py-spy dump would have shown), and one line when it
# ends: how long it took and what it asked for. Other paths are not timed.

SLOW_RENDER_SECONDS = 2.0

_render_started: dict[int, tuple[float, dict]] = {}  # the thread of a running callback request -> when it started, what it asked for
_render_stacks_written: set[int] = set()  # the threads whose stacks were written while their request ran
_render_lock = threading.Lock()
_render_watchdog: threading.Thread | None = None
_render_watchdog_stop = threading.Event()


def _callback_outputs(asked: dict) -> str:
    """What a callback request asked for, its two keys cut the way the refused-callback line cuts them (T-452): the slow-render line quotes it."""
    return f"output={_cut_client_text(asked.get('output'))}; outputs={_cut_client_text(asked.get('outputs'))}"


@server.before_request
def _callback_request_started() -> None:
    """Note when a callback request starts and what it asks for (the body is read here, before the callback runs)."""
    if request.path == "/_dash-update-component":
        asked = request.get_json(silent=True) or {}
        with _render_lock:
            _render_started[threading.get_ident()] = (
                time.perf_counter(),
                {"asked": _callback_outputs(asked), "changed": _cut_client_text(asked.get("changedPropIds"))},
            )  # ids only: input values may be the user's own text


_DASH_CATCH_ALL = "/<path:path>"  # Dash names a route's endpoint after its rule


@server.before_request
def _unknown_path_is_not_found() -> None:
    """Answer 404 to a path that matches no route (T-348).

    Dash adds a catch-all route (``/<path:path>``, for ``dcc.Location``) that served the page to any path, so an old
    link or an API path under the dashboard's name answered 200 with the dashboard. The dashboard has one page, at
    ``/``; its own routes and Dash's internal ones have their own rules and never reach the catch-all.
    """
    if request.endpoint == _DASH_CATCH_ALL:
        abort(404)


@server.after_request
def _slow_callback_request(response):
    """One line for a callback request that took ``SLOW_RENDER_SECONDS`` or more."""
    with _render_lock:
        noted = _render_started.get(threading.get_ident())
    if noted is not None and time.perf_counter() - noted[0] >= SLOW_RENDER_SECONDS:
        logger.warning("Slow render: %.2f s for %s, changed %s.", time.perf_counter() - noted[0], noted[1]["asked"], noted[1]["changed"])
    return response


@server.teardown_request
def _callback_request_finished(_error: BaseException | None = None) -> None:
    """Forget the request of this thread whatever happened in it: teardown runs after errors too."""
    with _render_lock:
        _render_started.pop(threading.get_ident(), None)
        _render_stacks_written.discard(threading.get_ident())


def _write_stacks_of_slow_renders(now: float | None = None) -> int:
    """Write the stacks of every thread once per callback request still running after ``SLOW_RENDER_SECONDS``; how many."""
    now = time.perf_counter() if now is None else now
    with _render_lock:
        slow = [(ident, now - noted[0]) for ident, noted in _render_started.items() if now - noted[0] >= SLOW_RENDER_SECONDS and ident not in _render_stacks_written]
        for ident, _ in slow:
            _render_stacks_written.add(ident)
    frames = sys._current_frames()
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    for ident, elapsed in slow:
        lines = [f"A render is still running after {elapsed:.1f} s in thread {names.get(ident, ident)}; the stacks of every thread follow."]
        for thread_ident, frame in frames.items():
            lines.append(f"--- thread {names.get(thread_ident, thread_ident)}")
            lines.extend(traceback.format_stack(frame))
        logger.warning("\n%s", "".join(lines))
    return len(slow)


def _watch_slow_renders(interval: float) -> None:
    """The loop of the watch: look every ``interval`` seconds until told to stop; a failure costs one line, not the watch."""
    while not _render_watchdog_stop.wait(interval):
        try:
            _write_stacks_of_slow_renders()
        except Exception as e:  # the watch must outlive a bad round
            logger.error(f"The slow-render watch failed on one round and goes on: {error_text(e)}\n{error_frames(e)}")


def start_slow_render_watchdog(interval: float = 0.5) -> threading.Thread:
    """Start the watch for this process (the dashboard launcher does); started again, it is the same thread."""
    global _render_watchdog
    with _render_lock:
        if _render_watchdog is None or not _render_watchdog.is_alive():
            _render_watchdog_stop.clear()
            _render_watchdog = threading.Thread(target=_watch_slow_renders, args=(interval,), name="slow-render-watch", daemon=True)
            _render_watchdog.start()
        return _render_watchdog


def stop_slow_render_watchdog() -> None:
    """End the watch and wait for its thread (tests use it; the process ends with the thread still there)."""
    with _render_lock:
        thread = _render_watchdog
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        _render_watchdog_stop.set()
        thread.join(timeout=5)


@server.route("/api-docs")
def api_docs_redirect():
    """Convenience redirect to the public FastAPI Swagger UI."""
    return redirect(f"{PUBLIC_API_BASE}/docs", code=302)


@server.route("/health")
def health():
    """Enhanced health endpoint with status calculation and caching."""
    try:
        # Try to get cached response first
        cached_response = health_monitor.get_cached_response("health")
        if cached_response:
            return jsonify(cached_response)

        # Calculate health status
        health_status = health_monitor.calculate_overall_health()

        # Convert to dict for JSON response
        response_data = health_status.model_dump()

        # Cache for 5 minutes
        health_monitor.set_cached_response("health", response_data, ttl_minutes=5)

        return jsonify(response_data)

    except Exception as e:
        # Fallback response on error
        return (
            jsonify(
                {
                    "status": "down",
                    "timestamp": datetime.now(UTC).isoformat(),
                    "version": "1.0.0",
                    "error": error_text(e),
                }
            ),
            500,
        )


@server.route("/layout-build")
def layout_build():
    """The build the process runs on: a page drawn from another one reloads itself once it is hidden and idle (T-191)."""
    return jsonify({"build": _LAYOUT_BUILD})


@server.route("/metrics")
def metrics():
    """Enhanced metrics endpoint with comprehensive ETL metrics and caching."""
    try:
        # Try to get cached response first
        cached_response = health_monitor.get_cached_response("metrics")
        if cached_response:
            return jsonify(cached_response)

        # Generate comprehensive metrics summary
        metrics_summary = health_monitor.generate_metrics_summary()

        # Convert to dict for JSON response
        response_data = metrics_summary.model_dump()

        # Cache for 5 minutes
        health_monitor.set_cached_response("metrics", response_data, ttl_minutes=5)

        return jsonify(response_data)

    except Exception as e:
        # Fallback response on error
        return (
            jsonify(
                {
                    "generated_at": datetime.now(UTC).isoformat(),
                    "error": error_text(e),
                    "total_sources": 0,
                    "total_items": 0,
                    "last_etl_run_times": {},
                    "error_rates_per_source": {},
                }
            ),
            500,
        )


# Register callbacks for the main app
# Callback for updating shortcuts in the Shortcuts Tab


# Callback for dynamic tab content loading
# Remove legacy dynamic loader with dead branches to avoid confusion
# (Tabs are rendered directly above per component.)


def _format_uptime(seconds: float | None) -> str:
    """Human-friendly uptime for the dashboard summary strip."""
    if seconds is None:
        return "desconocido"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h {minutes % 60} min"
    days = hours // 24
    return f"{days} d {hours % 24} h"


def _summary_card(label: str, value, hint: str = "") -> dbc.Col:
    """Build a compact operational summary card."""
    return dbc.Col(
        html.Div(
            [
                html.Div(label, className="ops-summary-card__label"),
                html.Div(value, className="ops-summary-card__value"),
                html.Div(hint, className="ops-summary-card__hint") if hint else None,
            ],
            className="ops-summary-card",
        ),
        xs=6,
        sm=6,
        lg=3,
    )


_TAB_RENDERERS = {
    "tab-news": render_news_tab,
    "tab-feeds": render_feeds_tab,
    # "tab-shortcuts" hidden (user feedback 2026-08-27) — renderer kept imported
    # so re-enabling is trivial; register_shortcuts_callbacks stays harmless.
    "tab-knowledge-garden": render_knowledge_garden_tab,
    "tab-videos": render_videos_tab,
    "tab-courses": render_courses_tab,
    "tab-4chan": render_fourchan_tab,
    "tab-scavenging": render_scavenging_tab,
    "tab-valencia": render_valencia_events_tab,
    "tab-cinema": render_cinema_tab,
    "tab-spanish-aid": render_spanish_public_aid_tab,
    "tab-arxiv-research": render_arxiv_research_tab,
    "tab-benchmarks": render_benchmarks_tab,
    "tab-markets": render_markets_tab,
    "tab-security": render_security_tab,
    "tab-tech-radar": render_tech_radar_tab,
    "tab-skills-mcp": render_skills_mcp_tab,
    "tab-games": render_games_tab,
    "tab-price-watch": render_price_watch_tab,
    "tab-notifications": render_notifications_tab,
    "tab-metrics": render_metrics_tab,
    "tab-digest": render_digest_tab,
}


@app.callback(Output("tab-content", "children"), Input("dashboard-tabs", "active_tab"))
def render_active_tab(active_tab):
    """Lazy-render the selected top-level tab.

    Previously every tab and nested sub-tab was serialized in the initial Dash
    layout. That made `_dash-layout` ~720KB and forced the browser to hydrate
    the entire application before the user could interact. Keep the tab chrome
    in the initial layout and render only the selected content on demand.

    A private tab asked for through the public hostname gets no answer (T-251): it is not in that page's bar, but
    a request can name it all the same.
    """
    if active_tab in hidden_tabs():
        raise PreventUpdate
    renderer = _TAB_RENDERERS.get(active_tab or "tab-news", render_news_tab)
    return html.Div(renderer(), className="lazy-tab-content")


@app.callback(
    [Output("ops-summary-collapse", "is_open"), Output("ops-summary-caret", "className"), Output("ops-summary-refresh", "disabled")],
    Input("ops-summary-toggle", "n_clicks"),
    prevent_initial_call=True,
)
def toggle_ops_summary(n_clicks):
    """Collapse/expand the operational summary (default collapsed) and start or stop its refresh."""
    is_open = bool(n_clicks % 2)
    caret = "wt-icon wt-icon-chevron-right wt-caret-open me-1" if is_open else "wt-icon wt-icon-chevron-right me-1"  # the same drawing, turned (assets/css/icons.css)
    return is_open, caret, not is_open


def _status_text(status: str) -> str:
    """The status of the system as the card writes it (T-248); the pill keeps the English value for its class."""
    return {"healthy": "sano", "ok": "sano", "degraded": "degradado", "down": "caído", "unknown": "desconocido"}.get(status, status)


@app.callback(
    Output("ops-summary-cards", "children"),
    [Input("ops-summary-refresh", "n_intervals"), Input("ops-summary-collapse", "is_open")],
    # The strip is collapsed until the user opens it, and the static layout reads no file on a page load
    # (T-322): the cards are read when it opens and every five minutes after, and not before (T-330).
    prevent_initial_call=True,
)
def update_ops_summary(_n_intervals, is_open):
    """Draw the top-of-dashboard health cards: when the strip opens and every five minutes after."""
    if not is_open:
        raise PreventUpdate  # the strip is closing: the cards stay as they are
    try:
        health_status = health_monitor.calculate_overall_health()
        details = health_status.details or {}
        status = health_status.status or "unknown"
        failed_sources = details.get("failed_sources") or []
        degraded_sources = details.get("degraded_sources") or []
        failure_percentage = details.get("failure_percentage", 0) or 0
        total_runs = details.get("total_etl_runs", 0) or 0
        failed_runs = details.get("failed_runs", 0) or 0

        status_value = html.Span(_status_text(status), className=f"status-pill status-pill--{status}")
        failed_hint = ", ".join(failed_sources[:3]) if failed_sources else "Ninguna fuente con fallos"
        if len(failed_sources) > 3:
            failed_hint += f" +{len(failed_sources) - 3} más"

        return dbc.Row(
            [
                _summary_card("Estado del sistema", status_value, f"{failure_percentage:.1f} % de las fuentes con fallo".replace(".", ",", 1)),
                _summary_card("Fuentes ETL", total_runs, f"{failed_runs} con fallo / {len(degraded_sources)} degradadas"),
                _summary_card("Fuentes con fallos", len(failed_sources), failed_hint),
                _summary_card("Tiempo activo del dashboard", _format_uptime(health_status.uptime_seconds), "Se actualiza solo cada 5 minutos"),
            ],
            className="g-3",
        )
    except Exception as exc:
        return dbc.Row(
            [
                _summary_card(
                    "Estado del sistema",
                    html.Span(_status_text("down"), className="status-pill status-pill--down"),
                    f"El resumen de salud falló: {error_text(exc)}",
                )
            ],
            className="g-3",
        )


# Register callbacks from other modules
register_fourchan_callbacks(app)
register_video_callbacks(app)
register_courses_callbacks(app)
register_spanish_aid_callbacks(app)
register_arxiv_callbacks(app)

register_news_search_callbacks(app)
register_feeds_callbacks(app)
register_knowledge_garden_callbacks(app)
register_scavenging_callbacks(app)
register_valencia_events_callbacks(app)
register_cinema_callbacks(app)
register_shortcuts_callbacks(app)
register_benchmarks_callbacks(app)
register_tech_radar_callbacks(app)
register_skills_mcp_callbacks(app)
register_markets_callbacks(app)
register_notifications_callbacks(app)
register_metrics_callbacks(app)
register_digest_callbacks(app)
register_changelog_callbacks(app)
register_games_callbacks(app)
register_price_watch_callbacks(app)
register_security_callbacks(app)


if __name__ == "__main__":
    # Note on data loading:
    # - The shortcuts of the palette and the changelog of the header are read with each page (_serve_layout).
    # - Each tab loads its data when it is first rendered (videos and courses call their ensure_* there).
    # - Importing app.py (as run_watchtower_dashboard.py does) reads nothing and logs nothing (T-322).
    # The paths within each component are resolved from the project root of get_project_root(), not the CWD.
    # The three lines of the check go through the logger, at DEBUG (T-454): the tab of the shortcuts says itself, at WARNING, when it cannot load them.
    logger.debug("Verifying data loaded for Watchtower Dashboard:")
    if get_shortcuts_data():
        logger.debug("Shortcuts data loaded successfully.")
    else:
        logger.debug("Shortcuts data might be missing.")

    app.run(debug=False, port=7780)  # same default as run_watchtower_dashboard.py
