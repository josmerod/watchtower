"""Security Tab — vulnerability intelligence + security news (keyless, T-050).

Aggregates the security feed (CISA KEV catalog + The Hacker News +
SecurityWeek + Krebs on Security) produced by
``src/etl/security/security_feeds_etl.py``. KEV entries (actively exploited
CVEs) surface first with ransomware-use flags; news follows. Since T-081 the
feed's ``stack_matches`` section (KEV crossed with the self-hosted stack) renders as
the "🧰 Tu stack" card plus a danger-toned match list — the CVEs actively
exploited that hit the homelab's own services. Since T-091 the same card area
also renders the OSV companion section: advisories of severity >= high from
OSV.dev/GHSA for the stack's own services (``osv_stack_latest.json`` written by
``src/etl/security/osv_stack_advisories_etl.py``), as an osv.dev-linked compact
list. Renders via the shared table builder, no callbacks — the files are
re-read each render so the 2h orchestrator cycle refreshes them.

Since T-261 the tab also reads the latest CVEs of the National Vulnerability
Database (``nvd_cve/output/nvd_cve_latest.json`` written by
``src/etl/intelligence/nvd_cve_etl.py``): the section «Últimos CVE», between
the exploited ones and the news, with a severity filter. The filter is the
tab's one callback; the files are still read on each render and on each change.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, html

from src.etl.security.stack_cves import total_stack_matches
from src.exceptions.base import error_frames, error_text
from src.utils.file_system import get_project_root
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.icons import icon
from src.web.dashboard.components.shared.table import render_items_table

logger = get_logger(__name__)

DATA_FILE = "security/security_latest.json"
OSV_DATA_FILE = "security/osv_stack_latest.json"
NVD_DATA_FILE = "nvd_cve/output/nvd_cve_latest.json"
MAX_ROWS = 120
SUMMARY_CHARS = 140  # the «Resumen» of the feed tables
# What security_feeds_etl.py writes after the description of a KEV entry, in English; the tab says it in Spanish (T-294)
_KEV_TAIL_MARKER = " — vendor: "
_RANSOMWARE_ES = {"Known": "Conocido", "Unknown": "Desconocido"}

# «Últimos CVE» (T-261). The filter is a minimum: «Alta» shows the critical ones too. «Todas» is the only value that
# shows the CVEs NVD has not rated yet, which are many right after publication.
CVE_ID = re.compile(r"CVE-\d{4}-\d{4,}")
ALL_SEVERITIES = "all"
DEFAULT_MIN_SEVERITY = "high"
SEVERITY_LEVELS: tuple[tuple[str, str, str], ...] = (
    ("critical", "Crítica", "danger"),
    ("high", "Alta", "warning"),
    ("medium", "Media", "info"),
    ("low", "Baja", "secondary"),
)
UNRATED_LABEL = "Sin puntuar"
UNRATED_COLOR = "secondary"
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
DESCRIPTION_CHARS = 240
_NO_DESCRIPTION = "No description available."  # what the ETL writes when NVD gives no English description


def _load_feed() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load the merged security feed plus stack matches from ``data/security/``.

    Supports both the current envelope (``{"items": [...], "stack_matches":
    [...]}``) and the legacy flat-list payload (matches default to empty), so
    a stale pre-T-081 file still renders.
    """
    path = Path(get_project_root()) / "data" / DATA_FILE
    if not path.exists():
        return [], []
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return [], []
    if isinstance(data, dict):
        items = data.get("items")
        matches = data.get("stack_matches")
        return (
            items if isinstance(items, list) else [],
            matches if isinstance(matches, list) else [],
        )
    return (data if isinstance(data, list) else []), []


def _load_osv_services() -> list[dict[str, Any]]:
    """Load the OSV stack advisory groups from ``data/security/`` (T-091).

    Reads ``osv_stack_latest.json`` — ``[{"repo", "service_label",
    "advisories": [...]}, ...]``. A missing or broken file yields ``[]`` so the
    OSV section simply stays quiet until the ETL's first successful run.
    """
    path = Path(get_project_root()) / "data" / OSV_DATA_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        return []
    services = data.get("services") if isinstance(data, dict) else None
    return services if isinstance(services, list) else []


def _parse_date(raw: str) -> datetime | None:
    """Strict ISO parser: naive → assumed UTC, aware kept as-is, non-ISO → None.

    Deliberately NOT ``utils.parse_date_universal``. Both take a date without
    a zone as UTC (since T-215), so KEV's date-only ``dateAdded`` lands on the
    same day in either. The shared one also reads what this feed's contract
    does not allow into the "recent" counts: other formats (``30/11/2026``),
    a month or a year alone (``2026-11``), and a Unix time (``1761943200``).
    """
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    # KEV dateAdded is date-only → naive; make it comparable with UTC "now"
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _render_summary_cards(entries: list[dict[str, Any]]) -> dbc.Row:
    """Top-row cards: KEV shown, KEV last 7 days, ransomware-linked, news count."""
    kev = [e for e in entries if e.get("source") == "cisa_kev"]
    now = datetime.now(UTC)
    week_ago = now - timedelta(days=7)
    recent = [e for e in kev if (d := _parse_date(e.get("published", ""))) and d >= week_ago]
    ransomware = [e for e in kev if e.get("ransomware_use") == "Known"]

    def card(value: str, label: str, extra: str = "") -> dbc.Col:
        return dbc.Col(
            dbc.Card(
                dbc.CardBody(
                    [
                        html.H4(value, className=f"mb-0 {extra}" if extra else "text-danger mb-0"),
                        html.P(label, className="text-muted small mb-0"),
                    ]
                )
            ),
            xs=12,
            sm=6,
            md=3,
        )

    return dbc.Row(
        [
            card(str(len(kev)), "CVEs explotados (catálogo activo)"),
            card(str(len(recent)), "KEV añadidos últimos 7d", extra="text-warning"),
            card(str(len(ransomware)), "Con uso ransomware", extra="text-danger"),
            card(str(len(entries) - len(kev)), "Noticias de seguridad", extra="text-info"),
        ],
        className="mb-4",
    )


def _render_stack_section(stack_matches: list[dict[str, Any]]) -> list[Any]:
    """Render the "🧰 Tu stack" card plus, when there are hits, the match list.

    Calm state (0 matches) is a quiet success card: "0 CVEs explotados afectan
    a tu stack". Any match flips it to danger tones and appends the
    highlighted list — one row per (service, CVE) with repo badge, NVD link,
    product, dateAdded and a ransomware badge when KEV flags campaign use.
    """
    total = total_stack_matches(stack_matches)
    if total == 0:
        return [
            dbc.Card(
                dbc.CardBody(
                    [
                        html.H5("🧰 Tu stack", className="small text-muted mb-1"),
                        html.P(
                            [icon("circle-check", "me-2"), "0 CVEs explotados afectan a tu stack"],
                            className="mb-0 text-success fw-bold",
                        ),
                    ]
                ),
                outline=True,
                color="success",
                className="mb-4",
            )
        ]

    rows: list[Any] = []
    for group in stack_matches:
        label = str(group.get("service_label") or group.get("repo") or "?")
        cves = group.get("cves")
        for entry in cves if isinstance(cves, list) else []:
            if not isinstance(entry, dict):
                continue
            cve = str(entry.get("cve") or "?")
            children: list[Any] = [
                dbc.Badge(label, color="warning", pill=True, className="me-2"),
                html.A(
                    cve,
                    href=f"https://nvd.nist.gov/vuln/detail/{cve}",
                    target="_blank",
                    className="fw-bold text-decoration-none text-danger me-2",
                ),
                html.Span(str(entry.get("product") or "—"), className="text-muted me-2"),
                html.Small(f"añadido {str(entry.get('dateAdded') or '')[:10]}", className="text-muted"),
            ]
            if entry.get("ransomware") == "Known":
                children.append(dbc.Badge("🔐 Ransomware", color="danger", pill=True, className="ms-2"))
            rows.append(html.Div(children, className="d-flex flex-wrap align-items-center py-1 border-bottom border-secondary-subtle"))

    return [
        dbc.Card(
            dbc.CardBody(
                [
                    html.H5("🧰 Tu stack", className="small mb-1"),
                    html.H4(f"{total}", className="text-danger mb-0"),
                    html.P("CVEs explotados activamente afectan a tu stack", className="text-danger small mb-0"),
                ]
            ),
            color="danger",
            className="mb-3",
        ),
        dbc.Card(
            dbc.CardBody(
                [
                    html.H6([icon("zap", "me-2"), "CVEs que afectan a TU stack"], className="text-danger mb-2"),
                    html.Div(rows),
                ]
            ),
            color="danger",
            outline=True,
            className="mb-4",
        ),
    ]


_OSV_SEVERITY_LABEL = {"CRITICAL": "Crítica", "HIGH": "Alta", "MODERATE": "Media", "MEDIUM": "Media", "LOW": "Baja"}


def _render_osv_section(services: list[dict[str, Any]]) -> list[Any]:
    """Render the OSV advisories companion card in the "🧰 Tu stack" area (T-091).

    A missing file (ETL not run yet) renders nothing; a calm file (0 advisories
    >= high) renders a quiet success card. Any hit flips to warning tones and
    appends the compact list — one row per advisory with service badge,
    osv.dev permalink, severity badge, CVSS score when exact, fixed-in version
    when known and the published date. The existing KEV card stays untouched.
    """
    if not services:
        return []
    total = sum(len(group.get("advisories") or []) for group in services if isinstance(group, dict))
    if total == 0:
        return [
            dbc.Card(
                dbc.CardBody(
                    [
                        html.H5("🛡️ OSV · Tu stack", className="small text-muted mb-1"),
                        html.P(
                            [icon("circle-check", "me-2"), "Avisos OSV (≥ alta): 0 — tu stack está en calma"],
                            className="mb-0 text-success fw-bold",
                        ),
                    ]
                ),
                outline=True,
                color="success",
                className="mb-4",
            )
        ]

    rows: list[Any] = []
    for group in services:
        label = str(group.get("service_label") or group.get("repo") or "?")
        advisories = group.get("advisories")
        for advisory in advisories if isinstance(advisories, list) else []:
            if not isinstance(advisory, dict):
                continue
            advisory_id = str(advisory.get("id") or "?")
            severity = str(advisory.get("severity") or "?")
            children: list[Any] = [
                dbc.Badge(label, color="secondary", pill=True, className="me-2"),
                html.A(
                    advisory_id,
                    href=f"https://osv.dev/vulnerability/{advisory_id}",
                    target="_blank",
                    className="fw-bold text-decoration-none text-danger me-2",
                ),
                dbc.Badge(_OSV_SEVERITY_LABEL.get(severity, severity), color="danger" if severity == "CRITICAL" else "warning", pill=True, className="me-2"),
            ]
            if advisory.get("cvss_score") is not None:
                children.append(html.Small(f"CVSS {advisory['cvss_score']}", className="text-muted me-2"))
            if advisory.get("fixed_in"):
                children.append(dbc.Badge(f"corregido en {advisory['fixed_in']}", color="success", pill=True, className="me-2"))
            children.append(html.Small(str(advisory.get("published") or "")[:10], className="text-muted"))
            rows.append(html.Div(children, className="d-flex flex-wrap align-items-center py-1 border-bottom border-secondary-subtle"))

    return [
        dbc.Card(
            dbc.CardBody(
                [
                    html.H5("🛡️ OSV · Tu stack", className="small mb-1"),
                    html.H4(f"Avisos OSV (≥ alta): {total}", className="text-warning mb-0"),
                    html.P("Avisos OSV/GHSA para los servicios de tu stack", className="text-warning small mb-0"),
                ]
            ),
            color="warning",
            className="mb-3",
        ),
        dbc.Card(
            dbc.CardBody(
                [
                    html.H6([icon("bug", "me-2"), "Avisos OSV (≥ alta) en tu stack"], className="text-warning mb-2"),
                    html.Div(rows),
                ]
            ),
            color="warning",
            outline=True,
            className="mb-4",
        ),
    ]


# --- «Últimos CVE» (T-261) ---------------------------------------------------------------

_RANK_OF_CHOICE = {choice: len(SEVERITY_LEVELS) - index for index, (choice, _, _) in enumerate(SEVERITY_LEVELS)}
_RANK_OF_NVD_LABEL = {"CRITICAL": 4, "HIGH": 3, "MEDIUM": 2, "LOW": 1}
_LABEL_OF_RANK = {**{_RANK_OF_CHOICE[choice]: label for choice, label, _ in SEVERITY_LEVELS}, 0: UNRATED_LABEL}
_COLOR_OF_RANK = {**{_RANK_OF_CHOICE[choice]: color for choice, _, color in SEVERITY_LEVELS}, 0: UNRATED_COLOR}
_NO_DATE = datetime.min.replace(tzinfo=UTC)


def _load_cves() -> list[dict[str, Any]]:
    """Load the latest CVEs of NVD from ``data/nvd_cve/output/`` (T-261).

    ``nvd_cve_latest.json`` is the list ``nvd_cve_etl.py`` writes: at most one page of 50, the newest CVEs of a
    three-day window, and only when a run brought records. A missing file is the state before the first such run:
    ``[]``, and not a line in the log. A file that is not that list is ``[]`` and a warning. A record without a CVE
    id is left out, because its id builds the link to NVD.
    """
    path = Path(get_project_root()) / "data" / NVD_DATA_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError) as exc:
        logger.warning("NVD CVE file not readable at %s: %s", path, error_text(exc))
        return []
    if not isinstance(data, list):
        logger.warning("NVD CVE file at %s is not a list of records", path)
        return []
    records = [record for record in data if isinstance(record, dict)]
    kept = [record for record in records if isinstance(record.get("id"), str) and CVE_ID.fullmatch(record["id"])]
    if len(kept) < len(records):
        logger.warning("%d NVD records left out of %s: no CVE id", len(records) - len(kept), path)
    return kept


def _cvss_score(record: dict[str, Any]) -> float | None:
    """The CVSS base score when the record carries a number above zero."""
    score = record.get("cvss_score")
    if isinstance(score, (int, float)) and not isinstance(score, bool) and score > 0:
        return float(score)
    return None


def _severity_rank(record: dict[str, Any]) -> int:
    """4 for critical down to 1 for low; 0 for a CVE nobody has scored.

    NVD's label decides. When it is UNKNOWN but a score is there (the CVEs of a secondary source in the production
    file: labelled UNKNOWN with a CVSS of 4.7), the score places the record where CVSS places that score, which is
    all the label means.
    """
    rank = _RANK_OF_NVD_LABEL.get(str(record.get("severity") or "").upper())
    if rank:
        return rank
    score = _cvss_score(record)
    if score is None:
        return 0
    return 4 if score >= 9 else 3 if score >= 7 else 2 if score >= 4 else 1


def _severity_label(rank: int) -> str:
    """The Spanish name of a severity rank."""
    return _LABEL_OF_RANK[rank]


def _published_key(record: dict[str, Any]) -> tuple[datetime, str]:
    """Sort key: NVD's publication date; a record without a readable one sorts as the oldest."""
    raw = record.get("published")
    moment = _parse_date(raw) if isinstance(raw, str) else None
    return moment or _NO_DATE, str(record.get("id"))


def _filter_cves(records: list[dict[str, Any]], minimum: str | None) -> list[dict[str, Any]]:
    """The records of the chosen severity or above, newest first; ``all`` keeps the unrated ones too.

    A choice the control does not offer, or none, falls back to the default.
    """
    choice = str(minimum or "").strip().lower()
    if choice == ALL_SEVERITIES:
        kept = list(records)
    else:
        floor = _RANK_OF_CHOICE.get(choice, _RANK_OF_CHOICE[DEFAULT_MIN_SEVERITY])
        kept = [record for record in records if _severity_rank(record) >= floor]
    return sorted(kept, key=_published_key, reverse=True)


def _format_cve_date(raw: Any) -> str:
    """«1 dic 2026 13:45 UTC» (the form the price watch uses); «—» when NVD's date cannot be read.

    NVD publishes in UTC without a zone in the string; ``_parse_date`` reads a naive stamp as UTC.
    """
    moment = _parse_date(raw) if isinstance(raw, str) else None
    if moment is None:
        return "—"
    return f"{moment.day} {_MONTHS[moment.month - 1]} {moment.year} {moment:%H:%M} UTC"


def _shorten(text: str, limit: int = DESCRIPTION_CHARS) -> str:
    """``text`` cut at the last word before ``limit``, with an ellipsis when it was cut."""
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


def _kev_summary_es(entry: dict[str, Any]) -> tuple[str, str]:
    """The «Resumen» of a KEV entry in the dashboard's language: what the cell shows, and the whole of it (T-294).

    The ETL keeps the English tail — ``vendor: … · ransomware use: …`` — in ``summary``, which the API serves as it is.
    The tab rebuilds that tail from the entry's own fields, and keeps it whole under ``SUMMARY_CHARS``: the description,
    which CISA writes in English, gives way first. The whole line goes in the tooltip of the cell.
    """
    description = str(entry.get("summary") or "").split(_KEV_TAIL_MARKER, 1)[0].strip()
    tail: list[str] = []
    vendor = str(entry.get("vendor") or "").strip()
    ransomware = str(entry.get("ransomware_use") or "").strip()
    if vendor:
        tail.append(f"fabricante: {vendor}")
    if ransomware:
        tail.append(f"uso ransomware: {_RANSOMWARE_ES.get(ransomware, ransomware)}")
    suffix = f" — {' · '.join(tail)}" if tail else ""
    room = max(0, SUMMARY_CHARS - len(suffix) - 1)  # the ellipsis of a cut description has its place
    shown = (_shorten(description, room) if len(description) > room else description) + suffix
    return shown, description + suffix


def _feed_summary_cell(entry: dict[str, Any]) -> html.Small:
    """The «Resumen» cell of a feed row: a KEV entry in Spanish, a news item as its source wrote it."""
    if entry.get("source") == "cisa_kev":
        shown, whole = _kev_summary_es(entry)
        return html.Small(shown, className="text-muted", title=whole or None)
    return html.Small((entry.get("summary") or "")[:SUMMARY_CHARS], className="text-muted")


def _severity_cell(record: dict[str, Any]) -> list[Any]:
    """A badge with the severity, and the CVSS score beside it when there is one."""
    rank = _severity_rank(record)
    children: list[Any] = [dbc.Badge(_severity_label(rank), color=_COLOR_OF_RANK[rank], pill=True, className="me-2")]
    score = _cvss_score(record)
    if score is not None:
        children.append(html.Small(f"CVSS {score:.1f}".replace(".", ","), className="text-nowrap text-muted"))  # under the badge, never split
    return children


def _cve_cell(record: dict[str, Any]) -> html.A:
    """The CVE id, linked to its page on NVD."""
    cve_id = str(record["id"])
    return html.A(cve_id, href=f"https://nvd.nist.gov/vuln/detail/{cve_id}", target="_blank", className="text-decoration-none fw-bold")


def _summary_cell(record: dict[str, Any]) -> html.Small:
    """The start of the description, the whole of it in the ``title``."""
    description = str(record.get("description") or "").strip()
    shown = "Sin descripción." if not description or description == _NO_DESCRIPTION else description
    return html.Small(_shorten(shown), className="text-muted", title=shown)


_ON_ONE_LINE = {"className": "text-nowrap"}  # an id and a date are read whole; the table scrolls sideways on a phone, as its siblings do
_CVE_COLUMNS: list[dict[str, Any]] = [
    {"header": "Severidad", "cell": _severity_cell},
    {"header": "CVE", "cell": _cve_cell, "td_kwargs": _ON_ONE_LINE},
    {"header": "Fecha de publicación", "cell": lambda record: _format_cve_date(record.get("published")), "td_kwargs": _ON_ONE_LINE},
    {"header": "Resumen", "cell": _summary_cell},
]


def _render_cve_results(records: list[dict[str, Any]], minimum: str | None = DEFAULT_MIN_SEVERITY) -> Any:
    """The list for a choice of severity, or why there is none.

    No file or an empty one is «Sin datos todavía», the same on the first render and after a change of the filter; a
    filter nothing matches is said in its own words. The count says how many of the file's records are shown.
    """
    if not records:
        return dbc.Alert("Sin datos todavía", color="info")
    shown = _filter_cves(records, minimum)
    if not shown:
        return dbc.Alert("Ningún CVE con esta severidad.", color="info")
    return [html.Small(f"Mostrando {len(shown)} de {len(records)}", className="text-muted"), render_items_table(shown, _CVE_COLUMNS)]


def _render_cve_section(records: list[dict[str, Any]], minimum: str = DEFAULT_MIN_SEVERITY) -> list[Any]:
    """The section «Últimos CVE»: its heading, the severity control and the list behind it.

    The control stays in the page when there is nothing to show: a callback whose Input is gone never fires again.
    """
    options = [{"label": label, "value": choice} for choice, label, _ in SEVERITY_LEVELS] + [{"label": "Todas", "value": ALL_SEVERITIES}]
    return [
        html.Div(
            [
                html.H6([icon("bug", "me-2"), "Últimos CVE"], className="mb-0"),
                html.Small("los más recientes publicados en NVD", className="text-muted"),
            ],
            className="d-flex flex-wrap align-items-baseline gap-2 mt-4 mb-2",
        ),
        html.Div(
            [
                html.Label("Severidad mínima", className="small text-muted mb-1", htmlFor="security-cve-severity"),
                dbc.Select(id="security-cve-severity", options=options, value=minimum, size="sm", className="w-auto"),
            ],
            className="mb-2",
        ),
        html.Div(_render_cve_results(records, minimum), id="security-cve-results"),
    ]


def register_security_callbacks(app: Dash) -> None:
    """Wire the Security tab's callbacks: one callback per Output id."""

    @app.callback(
        Output("security-cve-results", "children"),
        Input("security-cve-severity", "value"),
        prevent_initial_call=True,
    )
    def update_cve_results(minimum: str | None) -> Any:
        """Redraw «Últimos CVE» for the severity chosen: the file is read again, as on every render."""
        try:
            return _render_cve_results(_load_cves(), minimum or DEFAULT_MIN_SEVERITY)
        except Exception as e:  # show the failure in the tab instead of breaking the app
            logger.error(f"Security CVE filter failed: {error_text(e)}\n{error_frames(e)}")
            return dbc.Alert("No se pudo leer el fichero de CVE.", color="danger")


def render_security_tab() -> html.Div:
    """Render the Security tab: summary cards, severity-ordered feed tables and the latest CVEs."""
    entries, stack_matches = _load_feed()
    osv_services = _load_osv_services()
    cves = _load_cves()
    kev = [e for e in entries if e.get("source") == "cisa_kev"]
    news = [e for e in entries if e.get("source") != "cisa_kev"]

    columns = [
        {
            "header": "Severidad",
            "cell": lambda e: dbc.Badge("🔴 Exploitado" if e.get("source") == "cisa_kev" else "📰 Noticia", color="danger" if e.get("source") == "cisa_kev" else "info", pill=True),
        },
        {
            "header": "Título",
            "cell": lambda e: html.A(
                e.get("title", "?"),
                href=e.get("link") or "#",
                target="_blank",
                className="text-decoration-none fw-bold" if e.get("source") == "cisa_kev" else "text-decoration-none",
            ),
        },
        {"header": "Fuente", "cell": lambda e: e.get("source", "?")},
        {"header": "Fecha", "cell": lambda e: str(e.get("published", ""))[:10]},
        {"header": "Resumen", "cell": _feed_summary_cell},
    ]

    return html.Div(
        [
            html.Div(
                [
                    html.H3(
                        [icon("shield", "me-2 text-primary"), "Security"],
                        className="mb-1",
                    ),
                    html.P(
                        "CISA KEV (CVEs explotados activamente) + The Hacker News, SecurityWeek y Krebs on Security — sin clave, refresco cada 2 h.",
                        className="text-muted mb-3",
                        style={"fontSize": "0.9rem"},
                    ),
                ]
            ),
            _render_summary_cards(entries),
            *_render_stack_section(stack_matches),
            *_render_osv_section(osv_services),
            html.H6("🔴 Vulnerabilidades explotadas (KEV — más recientes primero)", className="mb-2"),
            render_items_table(kev, columns, empty_message="Todavía no hay datos de KEV. Ejecuta el ETL de seguridad.", wrap_scroll=True),
            *_render_cve_section(cves),
            html.H6("📰 Noticias de seguridad", className="mt-4 mb-2"),
            render_items_table(news, columns, empty_message="Todavía no hay noticias de seguridad.", wrap_scroll=True),
        ]
    )
