"""Digest Tab — weekly "last week" summary (T-054).

Renders ``data/insights/digest_latest.json`` written by
``src/etl/analytics/weekly_digest_etl.py``: top trending terms, best radar
articles and crypto market movers, plus optional context blocks (courses
watcher events, data freshness). Every section degrades to an empty state
when its data is missing — the tab never crashes on a partial digest.

One block does not come from the digest file: «Hoy en València» (T-219), the
daily summary of the Valencia Events tab, read from the events file and built
by that tab's own functions, with a link that opens the tab.
"""

import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash_bootstrap_components as dbc
from dash import ALL, Dash, Input, Output, html
from dash.development.base_component import Component
from dash.exceptions import PreventUpdate

from src.exceptions.base import error_text
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.web.dashboard.components import valencia_events_new_tab as valencia_tab
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.table import create_refresh_button
from src.web.dashboard.utils import only_inserted

logger = get_logger(__name__)

DATA_FILE = "insights/digest_latest.json"
# The events of the Valencia Events tab, read for the «Hoy en València» block.
VALENCIA_EVENTS_FILE = "valencia_events/valencia_events.json"
_MADRID = ZoneInfo("Europe/Madrid")
# The way the page names a month: in Spanish and in lower case, as Metrics, Notifications and Security name it.
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def _load_digest() -> dict[str, Any]:
    """Load the digest snapshot from ``data/insights/`` (empty when missing)."""
    path = Path(get_project_root()) / "data" / DATA_FILE
    if not path.exists():
        return {}
    try:
        data = json.loads(read_text(path))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        logger.warning(f"Unreadable digest file {path}: {error_text(e)}")
        return {}


def _load_valencia_events() -> list[dict[str, Any]]:
    """The events of the Valencia Events tab (empty when the file is absent or unreadable)."""
    path = Path(get_project_root()) / "data" / VALENCIA_EVENTS_FILE
    try:
        events = json.loads(read_text(path))
    except (OSError, ValueError):
        return []
    return [event for event in events if isinstance(event, dict)] if isinstance(events, list) else []


def _fmt_pct(value: Any) -> str:
    """Format a percentage with sign (None → em dash)."""
    if value is None:
        return "—"
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError):
        return "—"


def _fmt_dt(raw: Any) -> str:
    """Human-friendly '28 ago 2026 10:06' from an ISO string (fallback: raw).

    The instant is printed in the time of València, as Cinema and Valencia print
    theirs: the digest and the watchers write their stamps in UTC, and a stamp
    without its zone is UTC as well (T-409), so one instant is never printed two
    ways. ``read_stamp()`` answers the instant whichever way it is said (T-428).
    The month is named in Spanish and the day carries no zero, as on the other
    tabs: ``%b`` of ``strftime`` answers in the locale of the process, and the
    page said «Dec» inside a sentence in Spanish. A stamp that is no ISO date is
    shown as it comes.
    """
    text = str(raw or "")
    if not text:
        return ""
    try:
        moment = in_utc(read_stamp(text)).astimezone(_MADRID)
    except ValueError:
        return text
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M}"


def _card(title: str, body: Any, badge_text: str | None = None, color: str = "primary") -> dbc.Card:
    """Premium-minimal card shell with an optional count badge in the header."""
    header = [
        html.Span(title, className="fw-semibold"),
    ]
    if badge_text is not None:
        header.append(dbc.Badge(badge_text, color=color, pill=True, className="ms-2 align-middle"))
    return dbc.Card(
        [
            dbc.CardHeader(html.Div(header, className="d-flex align-items-center")),
            dbc.CardBody(body, className="p-0"),
        ],
        className="h-100 shadow-sm",
    )


def _terms_card(digest: dict[str, Any]) -> dbc.Card:
    """Términos 🔥 — top trending terms with mention/source counts."""
    terms = digest.get("top_terms") or []
    items = (
        dbc.ListGroup(
            [
                dbc.ListGroupItem(
                    [
                        html.Div(
                            [
                                html.Span(f"🔥 {t.get('term', '?')}", className="fw-semibold"),
                                dbc.Badge(f"{t.get('mentions', 0)} menciones · {t.get('sources', 0)} fuentes", color="danger", pill=True, className="float-end"),
                            ],
                            className="d-flex justify-content-between align-items-center w-100",
                        )
                    ],
                    className="py-2",
                )
                for t in terms
            ],
            flush=True,
        )
        if terms
        else html.P("Sin términos tendencia esta semana.", className="text-muted mb-0 p-3")
    )
    return _card("Términos 🔥", items, badge_text=str(len(terms)) if terms else None, color="danger")


def _radar_card(digest: dict[str, Any]) -> dbc.Card:
    """Mejores del Radar — top articles ranked by 🔥 mentions / recency."""
    articles = digest.get("radar_best") or []
    items = (
        dbc.ListGroup(
            [
                dbc.ListGroupItem(
                    [
                        html.A(a.get("title", "Untitled"), href=a.get("url") or "#", target="_blank", className="text-decoration-none fw-semibold"),
                        html.Div(
                            [html.Small(a.get("source", ""), className="text-muted")] + [dbc.Badge(f"🔥 {term}", color="danger", pill=True, className="ms-1") for term in a.get("trending_terms", [])],
                            className="mt-1",
                        ),
                    ],
                    className="py-2",
                )
                for a in articles
            ],
            flush=True,
        )
        if articles
        else html.P("Sin artículos del radar esta semana.", className="text-muted mb-0 p-3")
    )
    return _card("Mejores del Radar", items, badge_text=str(len(articles)) if articles else None, color="info")


def _movers_card(digest: dict[str, Any]) -> dbc.Card:
    """Movers 📈 — top 24h crypto gainers and losers."""
    movers = digest.get("market_movers") or {}
    gainers = movers.get("gainers") or []
    losers = movers.get("losers") or []

    def _rows(coins: list[dict[str, Any]], color: str) -> list[html.Div]:
        return [
            html.Div(
                [
                    html.Span(f"{c.get('name', '?')} ", className="fw-semibold"),
                    html.Small(f"({c.get('symbol', '')})", className="text-muted"),
                    dbc.Badge(_fmt_pct(c.get("change_24h_pct")), color=color, pill=True, className="float-end"),
                ],
                className="d-flex justify-content-between align-items-center px-3 py-2 border-bottom",
            )
            for c in coins
        ]

    body: html.Div | html.P
    if not gainers and not losers:
        body = html.P("Sin datos de mercado.", className="text-muted mb-0 p-3")
    else:
        movers_rows: list[Component] = [html.Small("Top ganadores 24h", className="text-success fw-semibold px-3 pt-3")]
        movers_rows += _rows(gainers, "success")
        movers_rows += [html.Small("Top perdedores 24h", className="text-danger fw-semibold px-3 pt-3")]
        movers_rows += _rows(losers, "danger")
        body = html.Div(movers_rows)
    return _card("Movers 📈", body, badge_text=str(len(gainers) + len(losers)) if (gainers or losers) else None, color="success")


def _context_row(digest: dict[str, Any]) -> dbc.Row:
    """Small context cards: courses-watcher events + data freshness snapshot."""
    courses = digest.get("courses_watcher")
    freshness = digest.get("freshness")

    courses_body = (
        html.Div(
            [
                html.H4(f"{courses.get('events_last_week', 0)}", className="text-primary mb-0"),
                html.P(f"eventos de cursos en 7 días · {courses.get('total_events', 0)} totales", className="text-muted small mb-0"),
                html.Small(f"Última comprobación: {_fmt_dt(courses.get('last_check'))}", className="text-muted"),
            ],
            className="p-3",
        )
        if courses
        else html.P("Vigilante de cursos sin datos.", className="text-muted mb-0 p-3")
    )

    fresh_body = (
        html.Div(
            [
                html.Div(
                    [
                        dbc.Badge(f"✓ {freshness['counts'].get('fresh', 0)} frescas", color="success", className="me-1"),
                        dbc.Badge(f"⏳ {freshness['counts'].get('stale', 0)} obsoletas", color="warning", className="me-1"),
                        dbc.Badge(f"⚠ {freshness['counts'].get('critical', 0)} críticas", color="danger"),
                    ],
                    className="mb-2",
                ),
                html.Small(f"Comprobado: {_fmt_dt(freshness.get('checked_at'))}", className="text-muted"),
            ],
            className="p-3",
        )
        if freshness
        else html.P("Vigilante de frescura sin datos.", className="text-muted mb-0 p-3")
    )

    return dbc.Row(
        [
            dbc.Col(_card("🎓 Cursos (vigilante)", courses_body), xs=12, lg=6, className="mb-3"),
            dbc.Col(_card("🩺 Frescura de datos", fresh_body), xs=12, lg=6, className="mb-3"),
        ],
        className="g-3",
    )


def _valencia_block() -> dbc.Row:
    """«Hoy en València» (T-219): the daily summary of the Valencia Events tab, and the link that opens it.

    The summary is the one of the tab's strip, built by the tab's own functions: what starts today
    and in the next seven days, by category, what is new, and the first events of the day. The
    permanent offers stay hidden: the switch that shows them lives in the tab.
    """
    events = _load_valencia_events()
    # A data-* wildcard prop: valid at runtime, absent from Dash's generated stubs.
    open_tab: dict[str, Any] = {"data-wt-open-tab": valencia_tab.VALENCIA_TAB_ID}
    link = html.A(
        [html.Span("Abrir Valencia Events "), icon("chevron-right", "ms-1")],
        href="#",
        className="text-info text-decoration-none small",
        title="Abrir la pestaña de Valencia Events",
        **open_tab,
    )
    if events:
        now = valencia_tab._now()  # the clock of the tab, in Valencia time
        summary = valencia_tab.daily_summary(events, now=now)
        body: Any = html.Div([html.Div(valencia_tab.today_body(summary, now=now), className="p-3"), html.Div(link, className="px-3 pb-3")])
        badge = str(len(summary["today"]))
    else:
        body = html.Div([html.P("Todavía no hay eventos de València.", className="text-muted mb-2 p-3 pb-0"), html.Div(link, className="px-3 pb-3")])
        badge = None
    return dbc.Row(dbc.Col(_card("Hoy en València", body, badge_text=badge, color="info"), xs=12, className="mb-3"), className="g-3")


def _render_content(digest: dict[str, Any]) -> list[Any]:
    """Build the tab body (three main cards + context row + «Hoy en València» + footer)."""
    if not digest:
        return [
            dbc.Alert(
                [
                    html.Div("Aún no hay digest. Genera el resumen semanal ejecutando:"),
                    html.Code("uv run python src/etl/analytics/weekly_digest_etl.py", className="d-block mt-2"),
                ],
                color="secondary",
                className="mt-2",
            ),
            _valencia_block(),  # read from the events file: there without a digest too
        ]
    period = digest.get("period") or {}
    footer = html.P(
        f"Generado: {_fmt_dt(digest.get('generated_at'))} · ventana de {period.get('days', 7)} días · refresco con cada ciclo del orquestador",
        className="text-muted small mt-2 mb-0",
    )
    return [
        dbc.Row(
            [
                dbc.Col(_terms_card(digest), xs=12, lg=4, className="mb-3"),
                dbc.Col(_radar_card(digest), xs=12, lg=4, className="mb-3"),
                dbc.Col(_movers_card(digest), xs=12, lg=4, className="mb-3"),
            ],
            className="g-3",
        ),
        _context_row(digest),
        _valencia_block(),
        footer,
    ]


def render_digest_tab() -> html.Div:
    """Render the Digest tab: weekly summary from data/insights/digest_latest.json."""
    digest = _load_digest()
    period = digest.get("period") or {}
    subtitle = f"Semana del {_fmt_dt(period.get('start'))} al {_fmt_dt(period.get('end'))}" if period else "Resumen de la última semana"
    refresh = create_refresh_button("digest")
    return html.Div(
        [
            html.Div(
                [
                    html.H3(
                        "📅 Digest",
                        className="mb-1",
                    ),
                    html.P(subtitle, className="text-muted mb-3", style={"fontSize": "0.9rem"}),
                ]
            ),
            dbc.Row(
                [
                    dbc.Col(width="auto", className="flex-grow-1"),
                    dbc.Col(refresh, width="auto", className="align-self-end pb-1"),
                ],
                className="g-2",
            ),
            html.Div(id="digest-content", children=_render_content(digest), className="mt-2"),
        ]
    )


def register_digest_callbacks(app: Dash) -> None:
    """Wire this tab's single refresh callback on the app."""

    @app.callback(
        Output("digest-content", "children"),
        Input({"type": "digest-refresh", "tab": ALL}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _refresh_digest(_n_clicks) -> list[Any]:
        """Re-read the digest snapshot and re-render the content block."""
        if only_inserted():  # the refresh buttons as the tab renders them, none clicked
            raise PreventUpdate
        try:
            return _render_content(_load_digest())
        except Exception as e:  # surface errors in the UI
            logger.error(f"Error refreshing digest: {error_text(e)}")
            return [dbc.Alert(f"Error refreshing digest: {error_text(e)}", color="danger")]
