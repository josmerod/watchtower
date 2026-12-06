"""The «Ayudas Públicas» tab (T-142, T-216): the calls and the granted subsidies the public portals publish.

The tab reads the files ``SPANISH_AID_SOURCES_CONFIG`` registers under ``data/spanish_public_aid/output/`` — one
per portal (España: calls and grants, GVA Oberta, LABORA, València, Godella, Burjassot), each written by its own
ETL and shaped as ``{"metadata": {...}, "items": [PortalAidModel...]}``. Every record says its territory
(``AidTerritory``) and its kind (``AidKind``), so one table serves every portal: it is narrowed by territory,
kind, source, "solo convocatorias abiertas" and a search term, and every change goes through one controller
callback. BDNS data is reused under its legal notice: the attribution it asks for is shown at the foot.
The labels are in Spanish.
"""

import unicodedata
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any

import dash
import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from src.exceptions.base import error_frames, error_text
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, BDNS_LEGAL_NOTICE_URL, AidKind, AidTerritory, PortalCallStatus
from src.repositories import BaseRepository
from src.services.data_loader import SPANISH_AID_SOURCES_CONFIG
from src.utils.logging import get_logger
from src.web.dashboard.components.shared.health import source_health_dots
from src.web.dashboard.components.shared.table import paginate, pagination_controls, render_items_table
from src.web.dashboard.search_utils import create_search_input

logger = get_logger(__name__)

# What the ETLs of src/etl/spanish_public_aid/ write, by source key: the same registry /api/v1/spanish-aid reads.
AID_FILES: dict[str, dict[str, Any]] = {key: {"path": Path(config["path"]), "name": config["name"], "territory": config["territory"]} for key, config in SPANISH_AID_SOURCES_CONFIG.items()}

CALL, GRANT = AidKind.CALL.value, AidKind.GRANT.value

# Ids of the tab. They are global in the page, so they carry the tab slug.
SEARCH_ID = "spanish-aid-search"
SEARCH_CLEAR_ID = f"{SEARCH_ID}-clear"
TERRITORY_ID = "spanish-aid-territory"
KIND_ID = "spanish-aid-kind"
SOURCE_ID = "spanish-aid-source"
OPEN_ID = "spanish-aid-open"
PER_PAGE_ID = "spanish-aid-per-page"
CLEAR_ID = "spanish-aid-clear"
REFRESH_ID = "spanish-aid-refresh"
RESULTS_ID = "spanish-aid-results"
CONTROLS_ID = "spanish-aid-controls"  # the cards and the filters: hidden, never dropped, while there is no record
PAGER_ID = "spanish-aid-pager"
PREV_ID, NEXT_ID = "spanish-aid-prev", "spanish-aid-next"
PAGE_STORE_ID = "spanish-aid-page"

ALL = "all"
OPEN_VALUE = "open"
TERRITORY_ORDER = list(AidTerritory)  # Burjassot, València, Godella, Comunitat Valenciana, España: local to state
KIND_OPTIONS = [{"label": "Todas", "value": ALL}, {"label": "Convocatorias", "value": CALL}, {"label": "Subvenciones concedidas", "value": GRANT}]
PER_PAGE_OPTIONS = (25, 50, 100)
DEFAULT_PER_PAGE = 25
# The search box sends its value once the user pauses for this many milliseconds.
DEBOUNCE_MS = 400
STATUS_LIMIT = 28
# How BDNS names the instruments of a grant, shortened for a badge.
_INSTRUMENTS = {
    "Subvención y entrega dineraria sin contraprestación": "Subvención",
    "Concurrencia": "Concurrencia competitiva",
    "Directa": "Concesión directa",
}

# The filters as the tab opens.
DEFAULT_CONTROLS: dict[str, Any] = {SEARCH_ID: "", TERRITORY_ID: ALL, KIND_ID: ALL, SOURCE_ID: ALL, OPEN_ID: []}


# --- Data loading ------------------------------------------------------------------------------------


def _as_record(item: dict[str, Any], territory: str) -> dict[str, Any] | None:
    """A row of the tab from a file item; None for anything that is not an aid record.

    The files since T-142 carry ``kind`` and ``territory``. The BDNS file of T-076 (a bare list of calls) gets
    them from its registry entry, so the tab is right from the deploy on and not only after the first cycle.
    """
    if item.get("kind") and item.get("territory"):
        return item
    if "amounts" in item or "bdns_id" in item:
        raw_amounts = item.get("amounts")
        amounts = raw_amounts if isinstance(raw_amounts, dict) else {}
        return {**item, "kind": CALL, "territory": territory, "source_name": "BDNS", "amount": amounts.get("total_budget"), "organizing_body": item.get("org"), "region": item.get("scope")}
    return None


class AidRecordsRepository(BaseRepository[list[dict[str, Any]]]):
    """The records of one portal file."""

    def __init__(self, source_key: str, path: Path, territory: str):
        self.source_key = source_key
        self.territory = territory
        super().__init__(data_path=path, cache_ttl_seconds=3600, enable_cache=True)

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        """The ``items`` of the file (a bare list for the older files) as rows of the tab."""
        items = raw_data.get("items") if isinstance(raw_data, dict) else raw_data
        if not isinstance(items, list):
            return []
        return [record for item in items if isinstance(item, dict) and (record := _as_record(item, self.territory)) is not None]


AID_REPOSITORIES: dict[str, AidRecordsRepository] = {key: AidRecordsRepository(key, entry["path"], entry["territory"]) for key, entry in AID_FILES.items()}


def load_aid_records(force_refresh: bool = False) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Every record of every registered file, each tagged with ``source_key``, and how each file fared.

    A file that is missing or unreadable is reported (``count`` 0, ``error``) and contributes nothing: one dead
    portal never empties the tab.
    """
    records: list[dict[str, Any]] = []
    status: dict[str, dict[str, Any]] = {}
    for key, repository in AID_REPOSITORIES.items():
        info: dict[str, Any] = {"name": AID_FILES[key]["name"], "path": AID_FILES[key]["path"], "count": 0, "updated": None, "error": None}
        try:
            if not repository.is_available():
                # Asked before the read: BaseRepository.get() logs a missing file as an error, and a portal that has
                # not produced anything yet is worth a line, not one per page view.
                info["error"] = "sin archivo todavía"
            else:
                items = repository.get(force_refresh=force_refresh)
                info["count"] = len(items)
                info["updated"] = repository.get_last_modified()
                records.extend({**item, "source_key": key} for item in items)
        except Exception as exc:  # a broken file is reported in the tab, not raised
            logger.warning("Ayudas: %s could not be read: %s", key, error_text(exc))
            info["error"] = error_text(exc)
        status[key] = info
    return records, status


# --- Filters and order -------------------------------------------------------------------------------


def _fold(text: Any) -> str:
    """Lower-case and accent-free ("Subvención" -> "subvencion")."""
    plain = unicodedata.normalize("NFD", str(text or "").lower())
    return "".join(ch for ch in plain if not unicodedata.combining(ch))


def _search_text(record: dict[str, Any]) -> str:
    """Where a search term is looked for: the title, the purpose, the beneficiary, the body, the place, the source and the BDNS number."""
    parts = [record.get(field) for field in ("title", "summary", "beneficiary", "beneficiary_id", "organizing_body", "region", "source_name", "status")]
    if record.get("bdns_id"):
        parts.append(f"BDNS {record['bdns_id']}")
    return _fold(" ".join(str(part) for part in parts if part))


def _matches(term: str, folded: str) -> bool:
    """Every word of the term appears somewhere: "aju dorm" finds the grants of "Ayuntamiento de Aldaia" for "Fomento"."""
    return all(word in folded for word in _fold(term).split())


def apply_filters(records: list[dict[str, Any]], *, territory: str = ALL, kind: str = ALL, source: str = ALL, open_only: bool = False, term: str = "") -> list[dict[str, Any]]:
    """The records the filters let through, in the order they came."""
    kept = []
    for record in records:
        if territory != ALL and record.get("territory") != territory:
            continue
        if kind != ALL and record.get("kind") != kind:
            continue
        if source != ALL and record.get("source_name") != source:
            continue
        if open_only and record.get("open_for_applications") is not True:
            continue
        if term and not _matches(term, _search_text(record)):
            continue
        kept.append(record)
    return kept


def _parse_date(value: Any) -> date | None:
    """``2026-12-18`` as the ETLs write it; a date-time and an empty value are accepted too."""
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date() if text else None
    except ValueError:
        return None


def _day(value: Any) -> date:
    """The date a record carries, or the earliest one when it carries none: last in a newest-first order."""
    return _parse_date(value) or date.min


def _ahead(value: Any) -> date:
    """The date a record carries, or the latest one when it carries none: last in a nearest-first order."""
    return _parse_date(value) or date.max


def _call_state(record: dict[str, Any]) -> int:
    """0 for an open call, 1 for one whose application period has not started, 2 when the source does not say, 3 for a closed one."""
    open_ = record.get("open_for_applications")
    if open_ is True:
        return 0
    if open_ is False:
        return 1 if record.get("status") == PortalCallStatus.UPCOMING.value else 3
    return 2


def sort_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Calls first, grants after; the input is left alone.

    Among the calls: the open ones with the nearest deadline first, then the upcoming ones (nearest
    opening first), then the ones whose state the source does not say (newest registration first, else
    the most recently seen), then the closed ones (most recently closed first). Grants go by concession
    date, newest first.
    """
    calls = [record for record in records if record.get("kind") != GRANT]
    grants = [record for record in records if record.get("kind") == GRANT]
    open_calls = [record for record in calls if _call_state(record) == 0]
    upcoming_calls = [record for record in calls if _call_state(record) == 1]
    unknown_calls = [record for record in calls if _call_state(record) == 2]
    closed_calls = [record for record in calls if _call_state(record) == 3]
    open_calls.sort(key=lambda record: _ahead(record.get("deadline_date")))
    upcoming_calls.sort(key=lambda record: _ahead(record.get("opening_date")))
    unknown_calls.sort(key=lambda record: _day(record.get("registered_date") or record.get("first_seen_date")), reverse=True)
    closed_calls.sort(key=lambda record: _day(record.get("deadline_date")), reverse=True)
    grants.sort(key=lambda record: _day(record.get("concession_date")), reverse=True)
    return open_calls + upcoming_calls + unknown_calls + closed_calls + grants


# --- Cells -------------------------------------------------------------------------------------------


def format_amount(value: float, currency: str = "EUR") -> str:
    """An amount the Spanish way: ``2.400,76 €``, ``200.000 €``, ``1.234.567,50 €``."""
    whole, _, decimals = f"{value:.2f}".partition(".")
    whole = f"{int(whole):,}".replace(",", ".")
    amount = f"{whole},{decimals}" if decimals != "00" else whole
    symbol = {"EUR": "€", "USD": "$", "GBP": "£"}.get(str(currency or "EUR").upper(), "")
    return f"{amount} {symbol}" if symbol else f"{amount} {currency}".strip()


def _truncate(text: str, limit: int = STATUS_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _highlight(text: str, term: str) -> Any:
    """``html.Mark`` around the first word of ``term`` found in ``text``, accent-insensitively."""
    folded = _fold(text)
    for word in _fold(term).split():
        index = folded.find(word)
        if index >= 0:
            return [text[:index], html.Mark(text[index : index + len(word)]), text[index + len(word) :]]
    return text


def status_label(record: dict[str, Any]) -> tuple[str, str]:
    """``(label, Bootstrap color)`` of a record: what the source says, never a guess."""
    status = str(record.get("status") or "").strip()
    if record.get("kind") == GRANT:
        instrument = _INSTRUMENTS.get(status, _truncate(status) if status else "Concedida")
        # A grant is conceded; an instrument no more specific than its kind (BDNS names it for every grant) adds nothing to the Tipo badge.
        return ("Concedida" if instrument == "Subvención" else instrument, "info")
    state = _call_state(record)
    if state == 0:
        return (PortalCallStatus.OPEN_ENDED.value, "success") if record.get("open_ended") else (PortalCallStatus.OPEN.value, "success")
    if state == 1:
        return PortalCallStatus.UPCOMING.value, "info"
    if state == 3:
        return PortalCallStatus.CLOSED.value, "secondary"
    return (_truncate(status), "info") if status else ("Sin estado", "secondary")


def _aid_cell(record: dict[str, Any], term: str = "") -> html.Div:
    """The title (a link to the official page); under it the beneficiary of a grant or the body of a call, then the place. The purpose goes in the tooltip."""
    title = str(record.get("title") or "Sin título")
    url = str(record.get("url") or "")
    body: Any = _highlight(title, term)
    grant = record.get("kind") == GRANT
    children: list[Any] = [html.A(body, href=url, target="_blank", rel="noopener noreferrer", className="fw-bold text-decoration-none text-info") if url else html.Span(body, className="fw-bold")]
    if grant:
        beneficiary = " · ".join(str(part) for part in (record.get("beneficiary_id"), record.get("beneficiary")) if part)
        if beneficiary:
            children.append(html.Div(_highlight(beneficiary, term) if term else beneficiary, className="small"))
    organizer = str(record.get("organizing_body") or "")
    if organizer:
        children.append(html.Div(organizer, className="small text-muted"))
    region = str(record.get("region") or "")
    if region and region != organizer:
        children.append(html.Div(_truncate(region, 60), className="small text-muted"))
    summary = str(record.get("summary") or "")
    return html.Div(children, className="wt-aid", title=summary or None)


def _kind_cell(record: dict[str, Any]) -> dbc.Badge:
    call = record.get("kind") == CALL
    return dbc.Badge("Convocatoria" if call else "Subvención", color="primary" if call else "info", pill=True, className="px-2 py-1 small")


def _status_cell(record: dict[str, Any]) -> dbc.Badge:
    label, color = status_label(record)
    status = str(record.get("status") or "")
    return dbc.Badge(label, color=color, pill=True, className="px-2 py-1 small", title=status if status and status != label else None)


def _date_cell(record: dict[str, Any], today: date) -> html.Div:
    """The date that matters: the concession for a grant; for a call, its deadline and how many days are left.

    A call whose application period has not started says when it opens, with its deadline under it (T-305).
    As for every call, today decides: the badge keeps what the last run read until the next one. A call the
    portal dates in no way says when it was first seen (T-307).
    """
    if record.get("kind") == GRANT:
        day = _parse_date(record.get("concession_date"))
        return html.Div(html.Span(f"Concedida el {day:%d/%m/%Y}" if day else "Sin fecha de concesión", className="text-nowrap"), className="small")
    deadline = _parse_date(record.get("deadline_date"))
    opening = _parse_date(record.get("opening_date"))
    registered = _parse_date(record.get("registered_date"))
    first_seen = _parse_date(record.get("first_seen_date"))
    upcoming = False
    if deadline is None:
        first = "Sin plazo (solicitable indefinidamente)" if record.get("open_ended") else "Sin fecha de plazo"
    elif opening is not None and opening > today:
        upcoming = True
        first = f"Abre el {opening:%d/%m/%Y} · en {_counted((opening - today).days, 'día', 'días')}"  # a day from now at the least: an opening today counts its deadline down
    elif deadline >= today:
        left = (deadline - today).days
        first = f"Fin de plazo {deadline:%d/%m/%Y}" + (" · hoy" if left == 0 else " · queda 1 día" if left == 1 else f" · quedan {left} días")
    else:
        first = f"Cerrada el {deadline:%d/%m/%Y}"
    children: list[Any] = [html.Span(first, className="text-nowrap")]
    if upcoming:
        children.append(html.Div(f"Fin de plazo {deadline:%d/%m/%Y}", className="small text-muted"))
    if registered:
        children.append(html.Div(f"Registro {registered:%d/%m/%Y}", className="small text-muted"))
    elif first_seen:
        children.append(html.Div(f"Vista por primera vez el {first_seen:%d/%m/%Y}", className="small text-muted"))
    return html.Div(children, className="small")


def _amount_cell(record: dict[str, Any]) -> Any:
    """The amount the source publishes; a dash when none does, never a guess."""
    amount = record.get("amount")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        what = "Importe concedido" if record.get("kind") == GRANT else "Presupuesto total de la convocatoria"
        return html.Span(format_amount(float(amount), str(record.get("currency") or "EUR")), className="text-nowrap", title=what)
    return html.Span("—", className="text-muted", title="La fuente no publica cuantía")


def _territory_cell(record: dict[str, Any]) -> dbc.Badge:
    territory = record.get("territory")
    try:
        label = AidTerritory(territory).label if isinstance(territory, str) else "—"
    except ValueError:
        label = "—"
    return dbc.Badge(label, color="secondary", pill=True, className="px-2 py-1 small")


def _source_cell(record: dict[str, Any]) -> html.Div:
    """The portal of origin, and under it the BDNS number when the record has one."""
    children: list[Any] = [html.Div(str(record.get("source_name") or "—"), className="small")]
    if record.get("bdns_id"):
        children.append(html.Div(f"BDNS {record['bdns_id']}", className="small text-muted"))
    return html.Div(children)


def build_aids_table(records: list[dict[str, Any]], term: str = "", today: date | None = None) -> Any:
    """The table of one page of aids; an alert when the page is empty."""
    today = today or _today()
    columns = [
        {"header": "Ayuda", "cell": lambda record: _aid_cell(record, term)},
        {"header": "Tipo", "cell": _kind_cell},
        {"header": "Estado", "cell": _status_cell},
        {"header": "Fecha", "cell": lambda record: _date_cell(record, today)},
        {"header": "Cuantía", "cell": _amount_cell},
        {"header": "Territorio", "cell": _territory_cell},
        {"header": "Fuente", "cell": _source_cell},
    ]
    return render_items_table(records, columns, empty_message="Ninguna ayuda en esta página.", size="sm")


# --- The view ----------------------------------------------------------------------------------------


def _counted(count: int, singular: str, plural: str) -> str:
    """``1 convocatoria``, ``4 abiertas``."""
    return f"{count} {singular if count == 1 else plural}"


def _count_line(matched: list[dict[str, Any]], term: str) -> html.Div:
    """How many records the filters let through, split into calls and grants."""
    calls = sum(1 for record in matched if record.get("kind") == CALL)
    open_ = sum(1 for record in matched if record.get("kind") == CALL and record.get("open_for_applications") is True)
    text = _counted(len(matched), "ayuda", "ayudas")
    detail = f"{_counted(calls, 'convocatoria', 'convocatorias')} ({_counted(open_, 'abierta', 'abiertas')}) · {_counted(len(matched) - calls, 'subvención concedida', 'subvenciones concedidas')}"
    matched_text = [html.Strong(text), html.Span(f" · {detail}", className="text-muted")]
    if term:
        matched_text.append(html.Span(f" que coinciden con «{term}»", className="text-muted") if len(matched) != 1 else html.Span(f" que coincide con «{term}»", className="text-muted"))
    return html.Div(matched_text, className="mb-2")


def _stat_cards(records: list[dict[str, Any]], status: dict[str, dict[str, Any]]) -> dbc.Row:
    """Four counts over every record, whatever the filters say."""
    calls = [record for record in records if record.get("kind") == CALL]
    grants = [record for record in records if record.get("kind") == GRANT]
    amounts = [float(record["amount"]) for record in grants if isinstance(record.get("amount"), (int, float)) and not isinstance(record.get("amount"), bool)]
    with_data = sum(1 for info in status.values() if info["count"])
    stats = [
        (str(sum(1 for record in calls if record.get("open_for_applications") is True)), "Convocatorias abiertas", "Convocatorias cuya fuente dice que admiten solicitudes"),
        (str(len(grants)), "Subvenciones concedidas", None),
        (format_amount(sum(amounts)) if amounts else "—", "Importe concedido", "Suma de las subvenciones con cuantía publicada, de todos los portales" if amounts else "Ningún portal publica cuantía todavía"),
        (f"{with_data} de {len(AID_FILES)}", "Portales con datos", None),
    ]
    cards = [
        dbc.Col(
            # dbc.Card takes no tooltip: the column's div carries it
            html.Div(
                dbc.Card(dbc.CardBody([html.H4(value, className="card-title mb-0"), html.P(label, className="card-text text-muted small mb-0")]), className="h-100 border border-secondary text-light"),
                className="h-100",
                title=tip,
            ),
            xs=6,
            md=3,
            className="mb-3",
        )
        for value, label, tip in stats
    ]
    return dbc.Row(cards, className="mb-3 g-3")


def _territory_options(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``"Todos los territorios"``, then each territory with its count, local to state."""
    counts = Counter(str(record.get("territory") or "") for record in records)
    return [{"label": "Todos los territorios", "value": ALL}] + [
        {"label": f"{territory.label} ({counts[territory.value]})" if counts[territory.value] else territory.label, "value": territory.value} for territory in TERRITORY_ORDER
    ]


def _source_options(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``"Todas las fuentes"``, then each source with its count, the one with most records first."""
    counts = Counter(str(record.get("source_name") or "") for record in records)
    by_count = sorted(((name, count) for name, count in counts.items() if name), key=lambda item: (-item[1], _fold(item[0])))
    return [{"label": "Todas las fuentes", "value": ALL}] + [{"label": f"{name} ({count})", "value": name} for name, count in by_count]


def _select(control_id: str, label: str, options: list[dict[str, Any]], value: Any) -> html.Div:
    return html.Div([html.Label(label, className="small text-muted mb-1", htmlFor=control_id), dbc.Select(id=control_id, options=options, value=value)])


def _filters_bar(records: list[dict[str, Any]]) -> html.Div:
    """Territory, kind, page size and search on one row; source, the open-only switch and the buttons under it."""
    search = create_search_input(SEARCH_ID, placeholder="Título, organismo, beneficiario, finalidad… (vale sin tildes)", debounce=DEBOUNCE_MS)
    search.className = ""  # inside the bar the row sets the spacing, not the group
    switch = dbc.Checklist(id=OPEN_ID, options=[{"label": "Solo convocatorias abiertas", "value": OPEN_VALUE}], value=[], switch=True, className="mb-0")
    buttons = html.Div(
        [
            dbc.Button("Limpiar filtros", id=CLEAR_ID, color="outline-secondary", size="sm"),
            dbc.Button("Actualizar datos", id=REFRESH_ID, color="outline-secondary", size="sm", title="Volver a leer los archivos sin esperar a la caché"),
        ],
        className="d-flex gap-2",
    )
    return html.Div(
        [
            dbc.Row(
                [
                    dbc.Col(_select(TERRITORY_ID, "Territorio", _territory_options(records), ALL), xs=6, md=3),
                    dbc.Col(_select(KIND_ID, "Tipo", KIND_OPTIONS, ALL), xs=6, md=3),
                    dbc.Col(_select(PER_PAGE_ID, "Por página", [{"label": str(number), "value": number} for number in PER_PAGE_OPTIONS], DEFAULT_PER_PAGE), xs=6, md=2),
                    dbc.Col([html.Label("Buscar", className="small text-muted mb-1", htmlFor=SEARCH_ID), search], xs=12, md=4),
                ],
                className="g-3 mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(_select(SOURCE_ID, "Fuente", _source_options(records), ALL), xs=12, md=6),
                    dbc.Col(html.Div(switch, className="d-flex flex-column gap-1 pt-1 h-100"), xs=12, md=3),
                    dbc.Col(html.Div(buttons, className="d-flex justify-content-end"), xs=12, md=3, className="d-flex align-items-end"),
                ],
                className="g-3",
            ),
        ],
        className="spanish-aid-filters border rounded-3 p-3 mb-3",
    )


def _header() -> dbc.Row:
    return dbc.Row(
        dbc.Col(
            [
                html.H2("🏛️ Ayudas Públicas", className="mb-1"),
                html.P(
                    "Convocatorias y subvenciones concedidas que publican los portales públicos, de lo local a lo estatal: Burjassot, València, Godella, Comunitat Valenciana y España.",
                    className="text-muted mb-0",
                ),
            ]
        ),
        className="mb-3 g-3",
    )


def _footnote(records: list[dict[str, Any]], status: dict[str, dict[str, Any]]) -> html.Div:
    """When the files were written, the BDNS attribution its legal notice asks for, and the portals without data."""
    updated = [info["updated"] for info in status.values() if isinstance(info.get("updated"), datetime)]
    lines: list[Any] = []
    if updated:
        # At the clock of the machine, as the days of the tab: the time comes from the repository with its zone (T-390).
        lines.append(f"Última actualización: {max(updated).astimezone():%d/%m/%Y %H:%M}. ")
    lines.append("Los ETL de cada portal se ejecutan en cada ciclo (./run_all_etl.sh).")
    children: list[Any] = [html.Div(lines, className="small")]
    if any(record.get("bdns_id") for record in records):
        children.append(
            html.Div(
                [
                    "Base de Datos Nacional de Subvenciones: ",
                    html.I(f"«{BDNS_ATTRIBUTION}»"),
                    " (",
                    html.A("aviso legal", href=BDNS_LEGAL_NOTICE_URL, target="_blank", rel="noopener"),
                    ").",
                ],
                className="small text-muted",
            )
        )
    silent = [info["name"] for info in status.values() if not info["count"]]
    if silent:
        children.append(html.Div("Sin datos todavía de: " + ", ".join(silent) + ".", className="small text-warning"))
    return html.Div(children, className="mt-3")


def _empty_state() -> dbc.Alert:
    return dbc.Alert(
        [
            html.H5("Ninguna ayuda con estos filtros", className="alert-heading"),
            html.P("Prueba otro territorio o tipo, o quita «Solo convocatorias abiertas». «Limpiar filtros» los deja como al abrir la pestaña.", className="mb-0"),
        ],
        color="info",
        className="mt-3",
    )


def _no_data_alert() -> dbc.Alert:
    return dbc.Alert(
        [
            html.H4("Todavía no hay datos de ayudas", className="alert-heading"),
            html.P("Los ETL de los portales aún no han guardado nada. Se ejecutan en cada ciclo (./run_all_etl.sh) o uno a uno:", className="mb-2"),
            html.P([html.Code("uv run python src/etl/spanish_public_aid/gva_subvenciones_etl.py"), " (y lo mismo para los demás ETL de esa carpeta)"], className="mb-0 small"),
        ],
        color="info",
    )


def _error_alert(action: str, detail: str) -> dbc.Alert:
    return dbc.Alert([html.H5(f"No se pudo {action}", className="alert-heading"), html.P(detail, className="mb-0 small")], color="danger", className="mt-3")


def _per_page(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PER_PAGE
    return number if number in PER_PAGE_OPTIONS else DEFAULT_PER_PAGE


def _today() -> date:
    """The day the deadlines count from."""
    return date.today()


def _view(records: list[dict[str, Any]], *, controls: dict[str, Any], page: int, per_page: int, today: date) -> tuple[list[Any], Any, int]:
    """What the results area shows for one set of filters: the count and the page, the pager, the page number."""
    term = str(controls[SEARCH_ID] or "")
    matched = sort_records(
        apply_filters(records, territory=controls[TERRITORY_ID] or ALL, kind=controls[KIND_ID] or ALL, source=controls[SOURCE_ID] or ALL, open_only=OPEN_VALUE in (controls[OPEN_ID] or []), term=term)
    )
    page_items, total_pages, page = paginate(matched, page, per_page)
    if page_items:
        results: list[Any] = [_count_line(matched, term), build_aids_table(page_items, term, today)]
    elif records:
        results = [_empty_state()]
    else:
        results = [_no_data_alert()]
    if page_items:
        label = f"Mostrando {(page - 1) * per_page + 1}–{(page - 1) * per_page + len(page_items)} de {len(matched)} · Página {page} de {total_pages}"
    else:
        label = "0 ayudas"
    return results, pagination_controls("spanish-aid", page, total_pages, len(page_items), len(matched), id_prefix="spanish-aid", label=label), page


def render_spanish_public_aid_tab() -> html.Div:
    """Return the default view of the tab; called every time it is selected."""
    try:
        records, status = load_aid_records()
        results, pager, page = _view(records, controls=DEFAULT_CONTROLS, page=1, per_page=DEFAULT_PER_PAGE, today=_today())
        has_data = bool(records)
        return html.Div(
            [
                _header(),
                html.Div(source_health_dots({entry["name"]: str(entry["path"]) for entry in AID_FILES.values()}, title="Archivos de datos (antigüedad):"), className="mb-3"),
                # Without records the filters have nothing to count: they stay in the page (a callback whose Input is
                # missing never runs) but take no room.
                html.Div([_stat_cards(records, status), _filters_bar(records)], id=CONTROLS_ID, hidden=not has_data),
                html.Div(results, id=RESULTS_ID),
                html.Div(pager, id=PAGER_ID, hidden=not has_data),
                dcc.Store(id=PAGE_STORE_ID, data=page),
                _footnote(records, status),
            ],
            className="p-4",
        )
    except Exception as e:
        logger.error(f"Ayudas: the tab could not be rendered: {error_text(e)}\n{error_frames(e)}")
        return html.Div([dbc.Alert(f"No se pudieron cargar las ayudas: {error_text(e)}", color="danger")], className="p-4")


# --- The controller ----------------------------------------------------------------------------------


def _plan(triggered: Any, prev_clicks: Any, next_clicks: Any, clear_clicks: Any, refresh_clicks: Any, search_clear: Any, current_page: Any) -> tuple[int, dict[str, Any] | None, bool]:
    """The page to show, the filters to apply when a button asks for it, and whether the files are read again.

    Raises:
        PreventUpdate: When the call is not a user action (a button shown, not clicked).
    """
    if not dash.ctx.triggered:
        raise PreventUpdate
    page = int(current_page or 1)
    if triggered in (PREV_ID, NEXT_ID):
        if not (next_clicks if triggered == NEXT_ID else prev_clicks):
            raise PreventUpdate
        return page + (1 if triggered == NEXT_ID else -1), None, False
    if triggered == CLEAR_ID:
        if not clear_clicks:
            raise PreventUpdate
        return 1, dict(DEFAULT_CONTROLS), False
    if triggered == REFRESH_ID:
        if not refresh_clicks:
            raise PreventUpdate
        return page, None, True
    if triggered == SEARCH_CLEAR_ID and not search_clear:
        raise PreventUpdate
    return 1, None, False  # any filter changed: back to the first page


def register_spanish_aid_callbacks(app: Dash) -> None:
    """Wire the tab: one controller for the table, the pager and the filters."""

    @app.callback(
        Output(RESULTS_ID, "children"),
        Output(PAGER_ID, "children"),
        Output(PAGE_STORE_ID, "data"),
        Output(SEARCH_ID, "value"),
        Output(TERRITORY_ID, "value"),
        Output(KIND_ID, "value"),
        Output(SOURCE_ID, "value"),
        Output(OPEN_ID, "value"),
        Input(SEARCH_ID, "value"),
        Input(SEARCH_CLEAR_ID, "n_clicks"),
        Input(TERRITORY_ID, "value"),
        Input(KIND_ID, "value"),
        Input(SOURCE_ID, "value"),
        Input(OPEN_ID, "value"),
        Input(PER_PAGE_ID, "value"),
        Input(PREV_ID, "n_clicks"),
        Input(NEXT_ID, "n_clicks"),
        Input(CLEAR_ID, "n_clicks"),
        Input(REFRESH_ID, "n_clicks"),
        State(PAGE_STORE_ID, "data"),
        prevent_initial_call=True,
    )
    def update_results(search, search_clear, territory, kind, source, open_only, per_page, prev_clicks, next_clicks, clear_clicks, refresh_clicks, current_page):
        """Rebuild the results for the filters as they stand. ``Limpiar filtros`` also resets the controls."""
        unchanged = dash.no_update
        # The "x" of the search box empties the term; the box itself holds it still.
        search_cleared = dash.ctx.triggered_id == SEARCH_CLEAR_ID
        try:
            page, new_controls, force_refresh = _plan(dash.ctx.triggered_id, prev_clicks, next_clicks, clear_clicks, refresh_clicks, search_clear, current_page)
            controls = (
                new_controls
                if new_controls is not None
                else {SEARCH_ID: "" if search_cleared else (search or ""), TERRITORY_ID: territory or ALL, KIND_ID: kind or ALL, SOURCE_ID: source or ALL, OPEN_ID: list(open_only or [])}
            )
            records, _status = load_aid_records(force_refresh=force_refresh)
            results, pager, page = _view(records, controls=controls, page=page, per_page=_per_page(per_page), today=_today())
        except PreventUpdate:
            raise
        except Exception as exc:  # show the failure in the tab instead of breaking the app
            logger.error(f"Ayudas: the results could not be rebuilt: {error_text(exc)}\n{error_frames(exc)}")
            return (_error_alert("actualizar la lista de ayudas", error_text(exc)), *([unchanged] * 7))
        # A filter change leaves the controls as they are; "Limpiar filtros" sets them back.
        shown: list[Any] = [unchanged] * 5 if new_controls is None else [controls[key] for key in (SEARCH_ID, TERRITORY_ID, KIND_ID, SOURCE_ID, OPEN_ID)]
        if search_cleared:
            shown[0] = ""
        return results, pager, page, *shown
