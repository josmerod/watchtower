"""The Valencia Events tab (T-143): what is on in Valencia, with the filters it takes to use it.

The tab reads ``data/valencia_events/valencia_events.json`` through a repository and shows one
paged table of the events that start in a window of days (the next 7 by default; today, the
weekend, the month or a custom range), narrowed by a search term, the category, the zone and
"solo gratis", in the order chosen. Every change goes through one controller callback, and the
date of an event is the readable local form the ETL wrote (T-178): ``start_local`` for the files
of T-143 and later, the rule of :func:`_format_event_date` for the older ones.

"Nuevos desde tu ultima visita" is shared by the server and ``assets/js/valencia_state.js``:
the script keeps the moment the tab was last opened in ``localStorage`` (``wt_valencia_last_visit``)
and hands it to the server through the ``valencia-last-visit`` store; the server answers with the
events first detected after it. Rows carry ``data-valencia-detected`` so the script can badge them.

«Hoy en València», the strip at the top, says what starts today and in the next seven days, counted
by category, marks «NUEVO» what the ETL first saw in the last day, and lists the first events of
the day; the Digest tab repeats it in a block with a link here (T-219).

The switch «Vista» chooses what the results area holds (T-219): the list, or the calendar, a month
grid next to the list (above it below 992 px). A day of the grid shows what is on that day, a span
on each of its days; a click filters the list to that day; the three buttons of the calendar move
the months, «Hoy» comes back to the current one. The month shown is kept in the ``valencia-cal-month``
store, and the view is remembered like the rest.

«Mapa» is the events on a map, above the list (T-219): the ETL geocodes each record (``lat`` and
``lon``, and ``metadata.geo_basis``: the venue, the address, the pin of the event's own page (T-265),
or the centre of the zone when none was found), the controller writes one hidden element per event
with coordinates and the script ``assets/js/valencia_map.js`` marks them with Leaflet, loaded from a
CDN only when the view is shown. The markers follow the filters and the switch of the permanent
offers, every page; the first view fits the block where most of them lie and the line under the map
counts the rest (T-265); when Leaflet or its tiles cannot load, the map gives way and the list
stands alone.

A permanent offer (a museum, a tour, a show that runs all year; ``is_permanent`` in the file) is
an offer, not a dated event (T-219): it is hidden until the switch «Mostrar ofertas permanentes»
shows it, and the switch is remembered. What the browser remembers lives in ``localStorage``
(``wt_valencia_prefs``) and reaches the server through the ``valencia-prefs`` store, one call for
every remembered choice. The labels are in Spanish.

«Fuente» offers the sources of the events the date range lists, with their counts (T-278): the week
by default, and under «Todas las fechas» every source, current or past, because that period lists
what is over too, at the end of the list, marked «finalizado».
"""

import json
import logging
import unicodedata
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, State, dcc, html
from dash.exceptions import PreventUpdate

from src.repositories import BaseRepository
from src.utils.text import plain_excerpt
from src.web.dashboard.components import saved_items
from src.web.dashboard.components.shared.cache import read_text
from src.web.dashboard.components.shared.table import paginate, pagination_controls, render_items_table
from src.web.dashboard.search_utils import create_search_input
from src.web.dashboard.utils import get_data_path

logger = logging.getLogger(__name__)

# Data file paths
VALENCIA_EVENTS_FILE = Path(get_data_path("valencia_events", "valencia_events.json"))
# How every source fared in the last run, written next to the events by the ETL.
VALENCIA_SOURCES_STATUS_FILE = Path(get_data_path("valencia_events", "sources_status.json"))


class ValenciaEventsNewRepository(BaseRepository[list[dict[str, Any]]]):
    """Repository for Valencia events data."""

    def __init__(self):
        """Initialize Valencia events repository."""
        super().__init__(
            data_path=VALENCIA_EVENTS_FILE,
            cache_ttl_seconds=3600,  # 1 hour cache
            enable_cache=True,
        )

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        """Transform JSON data into list of events.

        Args:
            raw_data: Raw JSON data

        Returns:
            List of event dictionaries
        """
        if isinstance(raw_data, list):
            return raw_data
        elif isinstance(raw_data, dict):
            return [raw_data]
        else:
            return []


# Create singleton instance
valencia_events_new_repo = ValenciaEventsNewRepository()


def load_valencia_events() -> list[dict[str, Any]]:
    """Load Valencia events data using repository pattern."""
    try:
        events = valencia_events_new_repo.get()
        logger.info(f"Loaded {len(events)} Valencia events from {VALENCIA_EVENTS_FILE}")
        return events
    except Exception as e:
        logger.error(f"Error loading Valencia events: {e}")
        return []


def load_sources_status() -> dict[str, Any]:
    """How every source fared in the last run; ``{}`` when the file is absent or unreadable."""
    try:
        data = json.loads(read_text(VALENCIA_SOURCES_STATUS_FILE))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


# Events are shown in the local time of the city. Meetup prints its start
# times in UTC ("2026-11-27T19:30:00.000Z"); visitvalencia and Eventbrite
# give calendar dates, which need no conversion.
_MADRID = ZoneInfo("Europe/Madrid")
_WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
# Where an event without a date goes in an order by date: last.
_FAR_FUTURE = datetime.max.replace(tzinfo=_MADRID)

# Ids of the tab. They are global in the page, so they carry the tab slug; valencia_state.js reads the same names.
SEARCH_ID = "valencia-search"
SEARCH_CLEAR_ID = f"{SEARCH_ID}-clear"
PERIOD_ID = "valencia-period"
FROM_ID = "valencia-from"
TO_ID = "valencia-to"
RANGE_ROW_ID = "valencia-range-row"
CATEGORY_ID = "valencia-category"
ZONE_ID = "valencia-zone"
SOURCE_ID = "valencia-source"
FREE_ID = "valencia-free"
ONLY_NEW_ID = "valencia-only-new"
ONGOING_ID = "valencia-ongoing"
SORT_ID = "valencia-sort"
PER_PAGE_ID = "valencia-per-page"
CLEAR_ID = "valencia-clear"
RESULTS_ID = "valencia-results"
PAGER_ID = "valencia-pager"
PREV_ID, NEXT_ID = "valencia-prev", "valencia-next"
PAGE_STORE_ID = "valencia-page"
LAST_VISIT_ID = "valencia-last-visit"
NEW_BOX_ID = "valencia-new-box"
NOTICE_ID = "valencia-new-notice"
SHOW_ALL_ID = "valencia-new-show-all"
MARK_SEEN_ID = "valencia-mark-seen"
# The permanent offers and what the browser remembers about the tab.
SHOW_PERMANENT_ID = "valencia-show-permanent"
PREFS_ID = "valencia-prefs"
STATS_ID = "valencia-stats"
ICS_BUTTON_ID = "valencia-ics-export-btn"
ICS_PAYLOAD_ID = "valencia-ics-events"
# «Hoy en València»: the strip at the top of the tab (T-219). Its body follows the permanent switch, so the
# controller re-renders it; its header, with the button, is rendered once with the tab.
STRIP_ID = "valencia-today-body"
TODAY_ID = "valencia-today-view"
# The tab as the dashboard names it: the link of the Digest block opens it (valencia_state.js).
VALENCIA_TAB_ID = "tab-valencia"
# The views of the results area (T-219): the list; the month calendar above the list of a day; «Para ti», the
# starred events and what starts in the chosen categories; the map above the list. The calendar column and its
# three buttons are always in the page (hidden in the list view): the buttons are Inputs of the controller, and
# a callback whose Input is missing never runs.
VIEW_ID = "valencia-view"
LIST_VIEW, CALENDAR_VIEW, FOR_YOU_VIEW, MAP_VIEW = "list", "calendar", "for_you", "map"
VIEWS = [{"label": "Lista", "value": LIST_VIEW}, {"label": "Calendario", "value": CALENDAR_VIEW}, {"label": "Para ti", "value": FOR_YOU_VIEW}, {"label": "Mapa", "value": MAP_VIEW}]
_VIEW_VALUES = {option["value"] for option in VIEWS}
RESULTS_COL_ID = "valencia-results-col"
CAL_COL_ID = "valencia-cal-col"
CAL_LABEL_ID = "valencia-cal-month-label"
CAL_GRID_ID = "valencia-cal-grid"
CAL_PREV_ID, CAL_TODAY_ID, CAL_NEXT_ID = "valencia-cal-prev", "valencia-cal-today", "valencia-cal-next"
# The month the calendar shows, "YYYY-MM"; the controller writes it and reads it back as a State.
CAL_MONTH_ID = "valencia-cal-month"
# The day of the grid that was clicked, ``{"day": "YYYY-MM-DD", "n": n}``: valencia_state.js hands it over
# through this store, as it does with the preferences. The day buttons are not Inputs of their own: they exist
# in the calendar view only, and the renderer refuses a pattern Input that matches nothing in the page, which
# would silence the whole controller in the list view.
DAY_STORE_ID = "valencia-day-picked"
# The map (T-219): the column, hidden unless the map view is chosen; the element Leaflet draws in, in the page
# from the start and never re-created (a callback writes to what is around it, never to it); the points, one
# hidden element per event with coordinates, that valencia_map.js reads and turns into markers; the line over
# the map that counts them; the notice the script shows when Leaflet or its tiles cannot load, in which case
# the map gives way and the list below stands alone.
MAP_COL_ID = "valencia-map-col"
MAP_ID = "valencia-map"
MAP_POINTS_ID = "valencia-map-points"
MAP_CAPTION_ID = "valencia-map-caption"
MAP_NOTICE_ID = "valencia-map-notice"
MAP_OUTSIDE_ID = "valencia-map-outside"  # T-265: the line under the map that counts the points outside the first view; the script fills it
# «Para ti» (T-219): the choice lives in the browser with the rest (``for_you`` of the preferences: the
# categories, and the zones when the user narrowed them), the stars in data/garden/saved_items.json through
# saved_items. A star is the garden's (T-136): a plain button kg_state.js flips, which writes the click into a
# request store of this tab and reads the state back in an outcome element of this tab.
SAVE_REQUEST_ID = "valencia-save-request"
SAVE_OUTCOME_ID = "valencia-save-outcome"
SAVED_TAB = "valencia"  # the origin written on every saved record of the tab
FOR_YOU_DAYS = 7  # «lo que empieza en los próximos días»: the window of the tab's default period
_STAR_CLASS = "ms-1 p-0 border-0 btn btn-sm"  # the garden's star (T-136), so kg_state.js flips these too
# The two columns of the results area: stacked below 992 px, side by side from there, the calendar on the left.
CAL_COL_CLASSES = "col-12 col-lg-5"
CAL_COL_HIDDEN = f"{CAL_COL_CLASSES} d-none"
RESULTS_COL_CLASSES = "col-12 col-lg-7"
RESULTS_COL_WIDE = "col-12 col-lg-12"
# The column of the map takes the whole row: a map wants the width, and the list follows below it.
MAP_COL_CLASSES = "col-12"
MAP_COL_HIDDEN = "col-12 d-none"
CAL_TITLES = 3  # the titles a day shows before saying how many more; below 768 px the days show dots and a count
CAL_WEEKS = 6  # the rows of the grid: the months that need five leave the last one to the next month
_MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")

# The period choices; the value is what the select holds.
DEFAULT_PERIOD = "week7"
PERIODS = [
    {"label": "Próximos 7 días", "value": "week7"},
    {"label": "Hoy", "value": "today"},
    {"label": "Este fin de semana", "value": "weekend"},
    {"label": "Esta semana", "value": "this_week"},
    {"label": "Este mes", "value": "this_month"},
    {"label": "Rango personalizado", "value": "custom"},
    {"label": "Todas las fechas", "value": "all"},
]
DEFAULT_SORT = "start"
SORTS = [
    {"label": "Fecha: más cercano primero", "value": "start"},
    {"label": "Fecha: más lejano primero", "value": "start_desc"},
    {"label": "Precio: más barato primero", "value": "price"},
    {"label": "Precio: más caro primero", "value": "price_desc"},
    {"label": "Detectados hace menos tiempo", "value": "newest"},
]
PER_PAGE_OPTIONS = (25, 50, 100)
DEFAULT_PER_PAGE = 25
ALL = "all"
NO_ZONE = "(sin zona)"
FREE_VALUE, NEW_VALUE, ONGOING_VALUE = "free", "new", "ongoing"
PERMANENT_VALUE = "permanent"
# The tag the file carried before the flag existed (T-219).
PERMANENT_TAG = "permanente"
# What the status line says of an agenda that did not answer, by the status the ETL writes; one it does
# not know (an older file) reads as the generic "no data". An empty agenda answered: it is said apart, as information.
_SILENT_REASONS = (("failed", "no se pudo leer"), ("blocked", "rechazó la petición"), ("", "sin datos de"))
_EMPTY_REASON = "sin eventos publicados"
# Events listed by the "Nuevos desde tu ultima visita" notice; the rest is behind its button.
NEW_NOTICE_LIMIT = 8
# How long after its start an event may end and still be shown as one session (a night that ends past midnight).
_SAME_SESSION = timedelta(hours=18)
DESCRIPTION_LIMIT = 180
# The price a source prints in words: up to this many characters it keeps its line like an amount («Anticipada:
# 20€», «Entrada libre»); a longer one, the tiers of a ticket, wraps when the column has no room and stops at
# three lines, the cell carrying it whole in its tooltip.
PRICE_TEXT_ONE_LINE_CHARS = 24
# The search box and the two dates of a custom range send their value once the user pauses for this many
# milliseconds. Not True for the dates: a debounce of True sends when the field loses focus or gets Enter, and
# the native calendar leaves the focus in the field, so the table waited for a click elsewhere.
DEBOUNCE_MS = 400

# The filters as the tab opens.
DEFAULT_CONTROLS: dict[str, Any] = {
    SEARCH_ID: "",
    PERIOD_ID: DEFAULT_PERIOD,
    FROM_ID: None,
    TO_ID: None,
    CATEGORY_ID: ALL,
    ZONE_ID: ALL,
    SOURCE_ID: ALL,
    FREE_ID: [],
    ONLY_NEW_ID: [],
    ONGOING_ID: [],
    SORT_ID: DEFAULT_SORT,
    SHOW_PERMANENT_ID: [],
}
# The filters the "see the new ones in the table" button applies: every date, only the new ones, newest first.
NEW_VIEW_CONTROLS: dict[str, Any] = {**DEFAULT_CONTROLS, PERIOD_ID: "all", ONLY_NEW_ID: [NEW_VALUE], SORT_ID: "newest"}
# The filters the «Ver hoy» button of the strip applies: today, every other filter as the tab opens.
TODAY_VIEW_CONTROLS: dict[str, Any] = {**DEFAULT_CONTROLS, PERIOD_ID: "today"}
# What the strip marks «NUEVO»: the ETL first saw the event less than this ago ("published since the previous day").
NEW_FOR_A_DAY = timedelta(hours=24)
STRIP_TITLES = 5  # how many events the strip lists before saying how many more
_WEEKDAYS_LONG = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

_CATEGORY_COLORS = {
    "música": "success",
    "fiestas": "success",
    "deporte": "success",
    "teatro": "primary",
    "danza": "primary",
    "humor": "primary",
    "tech": "info",
    "charlas y talleres": "info",
    "infantil": "warning",
    "ferias": "danger",
    "gastronomía": "danger",
}
# What the colours say on the map, where the name of the category is not on the marker: the families of
# _CATEGORY_COLORS, each with its colour, in the order of the legend.
_COLOR_FAMILIES = (
    ("success", "música, fiestas y deporte"),
    ("primary", "teatro, danza y humor"),
    ("info", "tech y charlas"),
    ("warning", "infantil"),
    ("danger", "ferias y gastronomía"),
    ("secondary", "otras categorías"),
)


def _now() -> datetime:
    """The current moment in Valencia; tests replace it."""
    return datetime.now(_MADRID)


def _parse_event_moment(raw: Any) -> datetime | None:
    """Parse a timestamp that carries a time of day; anything else gives None.

    Args:
        raw: ISO timestamp with or without a zone ("...T19:30:00.000Z",
            "...T19:00:00+02:00", "...T19:30:00").

    Returns:
        The datetime, aware when the text carries a zone, or None.
    """
    text = str(raw or "").strip()
    if "T" not in text:
        return None
    # A zone name in brackets ("+02:00[Europe/Madrid]") adds nothing to the offset before it.
    try:
        return datetime.fromisoformat(text.split("[")[0].replace("Z", "+00:00"))
    except ValueError:
        return None


def _aware(moment: datetime) -> datetime:
    """A moment of Valencia: a naive one is wall-clock time there."""
    return moment.replace(tzinfo=_MADRID) if moment.tzinfo is None else moment.astimezone(_MADRID)


def _event_start(event: dict[str, Any]) -> datetime | None:
    """Return when an event starts, as a Madrid wall-clock datetime.

    A source that gives a time of day keeps it; a bare date starts at
    midnight. A UTC evening that is already the next day in Spain starts
    on that next day.

    Args:
        event: Raw event dictionary from the repository.

    Returns:
        Naive datetime in Madrid time, or None when the event has no date.
    """
    for raw in (event.get("date_text"), event.get("start_date")):
        moment = _parse_event_moment(raw)
        if moment is not None:
            # A timestamp without a zone is taken as local time.
            return moment.astimezone(_MADRID).replace(tzinfo=None) if moment.tzinfo else moment
    return _parse_event_date(str(event.get("start_date") or ""))


def _start(event: dict[str, Any]) -> datetime | None:
    """When the event starts, aware: ``start_at`` when the ETL wrote it, else the rule of the older files."""
    moment = _parse_event_moment(event.get("start_at"))
    if moment is None:
        moment = _event_start(event)
    return _aware(moment) if moment is not None else None


def _end(event: dict[str, Any]) -> datetime | None:
    """When it ends, aware: the midnight after the last day for a span; None when the source gave no end."""
    moment = _parse_event_moment(event.get("end_at"))
    if moment is not None:
        return _aware(moment)
    start, last = _start(event), _parse_event_date(str(event.get("end_date") or ""))
    if start is None or last is None or last.date() <= start.date():
        return None  # an older file: end_date is the last day, and one day is no span
    return datetime.combine(last.date() + timedelta(days=1), time(0, 0), tzinfo=_MADRID)


def _is_over(event: dict[str, Any], now: datetime) -> bool:
    """Whether the event is over at ``now``; an event without a date never is."""
    end = _end(event)
    if end is not None:
        return end <= now
    start = _start(event)
    # A timed event whose end the source did not give lasts its day.
    return start is not None and start.date() < now.date()


def _is_past(event: dict[str, Any], now: datetime) -> bool:
    """Whether the event belongs to a day before today and is over. One dated today is listed all day (T-160)."""
    start = _start(event)
    return start is not None and start.date() < now.date() and _is_over(event, now)


def _is_ongoing(event: dict[str, Any], first_day: date) -> bool:
    """Whether the event began before ``first_day`` and is still on when that day starts (an exhibition, a festival)."""
    start = _start(event)
    return start is not None and start.date() < first_day and not _is_over(event, datetime.combine(first_day, time(0, 0), tzinfo=_MADRID))


def _parse_event_date(date_str: str) -> datetime | None:
    """Parse an event date in DD/MM/YYYY or ISO (YYYY-MM-DD) format."""
    if not date_str or not isinstance(date_str, str):
        return None
    try:
        # ISO format first (start_date may be YYYY-MM-DD or full ISO)
        iso_part = date_str.split("T")[0]
        if "-" in iso_part:
            parts = iso_part.split("-")
            if len(parts) == 3:
                return datetime(int(parts[0]), int(parts[1]), int(parts[2]))
        # Spanish DD/MM/YYYY
        if "/" in date_str:
            parts = date_str.split("/")
            if len(parts) == 3:
                return datetime(int(parts[2]), int(parts[1]), int(parts[0]))
    except (ValueError, TypeError):
        pass
    return None


def _is_upcoming_event(date_str: str, now: datetime, cutoff_date: datetime) -> bool:
    """Check if an event happens between now and the cutoff date."""
    event_date = _parse_event_date(date_str)
    if event_date is None:
        return False
    # start_date is a calendar date (midnight): an event dated today is still
    # upcoming at 23:00, so the window is compared day by day (T-160).
    return now.date() <= event_date.date() <= cutoff_date.date()


def _window(period: str, today: date, date_from: Any, date_to: Any) -> tuple[date, date | None]:
    """The days a period covers: the first one, and the last one or ``None`` for no upper end.

    A custom range with one end only is open on the other side; with none it is the default week.
    """
    if period == "today":
        return today, today
    if period == "weekend":
        # Saturday to Sunday of the current week; on Sunday that is yesterday and today.
        saturday = today - timedelta(days=1) if today.weekday() == 6 else today + timedelta(days=(5 - today.weekday()) % 7)
        return saturday, saturday + timedelta(days=1)
    if period == "this_week":
        return today, today + timedelta(days=6 - today.weekday())
    if period == "this_month":
        next_month = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        return today, next_month - timedelta(days=1)
    if period == "all":
        return today, None
    if period == "custom":
        first, last = _parse_event_date(str(date_from or "")), _parse_event_date(str(date_to or ""))
        if first is None and last is None:
            return today, today + timedelta(days=6)
        first_day = first.date() if first else today
        last_day = last.date() if last else None
        if last_day is not None and last_day < first_day:
            first_day, last_day = last_day, first_day
        return first_day, last_day
    return today, today + timedelta(days=6)  # "week7", and anything unknown


def _first_detected(event: dict[str, Any]) -> datetime | None:
    """The run that first saw the event, aware; None for the files written before T-143."""
    moment = _parse_event_moment(event.get("first_detected_at"))
    return _aware(moment) if moment is not None else None


def _category(event: dict[str, Any]) -> str:
    return str(event.get("category") or "otro")


def _zone(event: dict[str, Any]) -> str:
    return str(event.get("zone") or "").strip() or NO_ZONE


def _source(event: dict[str, Any]) -> str:
    """The key the ETL stores as ``source`` ("ivam.es"); "" when the record carries none."""
    return str(event.get("source") or "").strip()


def _source_label(event: dict[str, Any]) -> str:
    """The human name of the source ("IVAM"), as the ETL keeps it in the metadata; the key when the record has no label."""
    return str(_metadata(event).get("source_label") or "").strip() or _source(event)


def _is_permanent(event: dict[str, Any]) -> bool:
    """Whether the ETL flags the event as a permanent offer; a file written before T-219 carries the tag instead."""
    return bool(event.get("is_permanent")) or PERMANENT_TAG in [str(tag) for tag in (event.get("tags") or [])]


def _price(event: dict[str, Any]) -> float | None:
    """The price as a number: 0 when it is free, None when no source states one."""
    price = event.get("price")
    if price is None and event.get("is_free") is True:
        return 0.0  # an older file: the source said it is free and printed no amount
    return float(price) if isinstance(price, (int, float)) and not isinstance(price, bool) else None


def _fold(text: Any) -> str:
    """Lower-case and accent-free ("Música" -> "musica"); the length does not change, so a match maps back."""
    plain = unicodedata.normalize("NFD", str(text or "").lower())
    return "".join(ch for ch in plain if not unicodedata.combining(ch))


def _metadata(event: dict[str, Any]) -> dict[str, Any]:
    """What the source added to the record (its label, whether it was carried over...)."""
    metadata = event.get("metadata")
    return metadata if isinstance(metadata, dict) else {}


def _search_text(event: dict[str, Any]) -> str:
    """Where a search term is looked for: the name, the description, the place, the category and the source."""
    parts = [
        event.get("title"),
        event.get("description"),
        event.get("venue"),
        event.get("address"),
        event.get("zone"),
        _category(event),
        event.get("source"),
        _metadata(event).get("source_label"),
        " ".join(str(tag) for tag in event.get("tags") or []),
    ]
    return _fold(" ".join(str(part) for part in parts if part))


def _matches(term: str, folded: str) -> bool:
    """Every word of the term appears somewhere: "musica rusafa" finds a concert in Ruzafa."""
    return all(word in folded for word in _fold(term).split())


def _highlight(text: str, term: str) -> Any:
    """``html.Mark`` around the first word of ``term`` found in ``text``, accent-insensitively."""
    folded = _fold(text)
    for word in _fold(term).split():
        index = folded.find(word)
        if index >= 0:
            return [text[:index], html.Mark(text[index : index + len(word)]), text[index + len(word) :]]
    return text


def new_since(events: list[dict[str, Any]], stamp: datetime | None, now: datetime) -> list[dict[str, Any]]:
    """The events first detected after ``stamp`` that are still on; nothing when there is no stamp (a first visit)."""
    if stamp is None:
        return []
    return [event for event in events if (detected := _first_detected(event)) is not None and detected > stamp and not _is_past(event, now)]


def _lists_what_is_over(period: str | None) -> bool:
    """«Todas las fechas» lists what is over too (T-278): every other period keeps to what is still on."""
    return (period or DEFAULT_PERIOD) == "all"


def apply_filters(
    events: list[dict[str, Any]],
    *,
    now: datetime,
    period: str = DEFAULT_PERIOD,
    date_from: Any = None,
    date_to: Any = None,
    include_ongoing: bool = False,
    include_past: bool = False,
    category: str = ALL,
    zone: str = ALL,
    source: str = ALL,
    free_only: bool = False,
    new_only: bool = False,
    last_visit: datetime | None = None,
    term: str = "",
    include_permanent: bool = False,
) -> list[dict[str, Any]]:
    """The events the filters let through, in the order of the file (see :func:`sort_events`).

    An event is kept when it starts inside the window of the period. One that began earlier
    and is still on (an exhibition, a festival) is kept only with ``include_ongoing``; one
    that is over is kept only with ``include_past`` (T-278: «Todas las fechas» lists it too):
    inside the days of a window that has a last day like any other event, and whatever its
    day when the window has no last day. An event without a date fits no window: it is kept
    only when the window has no last day ("Todas las fechas", or a custom range open at the
    end). A permanent offer is kept only with ``include_permanent`` (T-219).

    Args:
        events: Raw event dictionaries from the repository.
        now: The current moment, aware.
        period: A value of :data:`PERIODS`.
        date_from: The first day of a custom range (ISO text), when chosen.
        date_to: The last day of a custom range (ISO text), when chosen.
        include_ongoing: Keep what began before the window and is still on.
        include_past: Keep what is over too: whatever its day when the window has no last day, inside the days otherwise.
        category: One category, or ``ALL``.
        zone: One zone, ``NO_ZONE`` or ``ALL``.
        source: The key of one source (``event["source"]``), or ``ALL``.
        free_only: Keep the free events only.
        new_only: Keep the events first detected after ``last_visit``.
        last_visit: The moment of the previous visit, aware.
        term: The search term.
        include_permanent: Keep the permanent offers too.

    Returns:
        The matching events.
    """
    first_day, last_day = _window(period, now.date(), date_from, date_to)
    folded = _fold(term)
    fresh = {id(event) for event in new_since(events, last_visit, now)} if new_only else set()
    kept = []
    for event in events:
        if not include_permanent and _is_permanent(event):
            continue
        start = _start(event)
        if start is None:
            # Without a date it fits no window: "Todas las fechas" only.
            in_window = last_day is None
        else:
            over = _is_past(event, now)
            if over and not include_past:
                continue
            if over:
                # What is over, listed on request, is kept whatever its day when the window has no last day, and inside its days otherwise.
                in_window = last_day is None or first_day <= start.date() <= last_day
            else:
                in_window = first_day <= start.date() and (last_day is None or start.date() <= last_day)
                in_window = in_window or (include_ongoing and _is_ongoing(event, first_day))
        if not in_window:
            continue
        if category != ALL and _category(event) != category:
            continue
        if zone != ALL and _zone(event) != zone:
            continue
        if source != ALL and _source(event) != source:
            continue
        if free_only and _price(event) != 0:
            continue
        if new_only and id(event) not in fresh:
            continue
        if folded and not _matches(folded, _search_text(event)):
            continue
        kept.append(event)
    return kept


def _price_key(event: dict[str, Any]) -> tuple[float, float]:
    top = event.get("price_max")
    return (_price(event) or 0.0, float(top) if isinstance(top, (int, float)) and not isinstance(top, bool) else 0.0)


def _last_day_of(event: dict[str, Any]) -> date | None:
    """The last day an event is on, when it is known: an all-day span ends at the midnight after it."""
    end = _end(event)
    if end is None:
        return None
    return end.date() - timedelta(days=1) if end.time() == time(0, 0) else end.date()


def sort_events(events: list[dict[str, Any]], sort_by: str, *, first_day: date, now: datetime) -> list[dict[str, Any]]:
    """Order the filtered events.

    By date, the ones that start inside the window come first (nearest or farthest first),
    then what began earlier and is still on, the ones closing first, then the events without
    a date, and last what is over (only «Todas las fechas» lists it, T-278), the latest first
    whatever the order. By price, the free and cheap ones first or the expensive ones first,
    and the events whose price no source states always last. "Newest" is by first detection.

    Args:
        events: Events that passed :func:`apply_filters`.
        sort_by: A value of :data:`SORTS`.
        first_day: The first day of the window, to tell what began earlier.
        now: The current moment, aware.

    Returns:
        A new list; ``events`` is left as it is.
    """
    if sort_by in ("price", "price_desc"):
        sign = -1 if sort_by == "price_desc" else 1
        return sorted(events, key=lambda event: (_price(event) is None, sign * _price_key(event)[0], sign * _price_key(event)[1], _start(event) or datetime.max.replace(tzinfo=_MADRID)))
    if sort_by == "newest":
        # Many events share a detection (one run): they keep the order by date of a first pass.
        by_date = sort_events(events, DEFAULT_SORT, first_day=first_day, now=now)
        return sorted(by_date, key=lambda event: (_first_detected(event) is not None, _first_detected(event) or datetime.min.replace(tzinfo=_MADRID)), reverse=True)
    undated = [event for event in events if _start(event) is None]
    over = [event for event in events if _start(event) is not None and _is_past(event, now)]
    running = [event for event in events if _start(event) is not None and not _is_past(event, now) and _is_ongoing(event, first_day)]
    starting = [event for event in events if _start(event) is not None and not _is_past(event, now) and not _is_ongoing(event, first_day)]
    starting.sort(key=lambda event: _start(event) or _FAR_FUTURE, reverse=sort_by == "start_desc")
    running.sort(key=lambda event: (_end(event) or _start(event), _start(event)))
    over.sort(key=lambda event: _start(event) or _FAR_FUTURE, reverse=True)
    return starting + running + undated + over


def _format_event_date(event: dict[str, Any]) -> str:
    """Build the date shown for an event, the same way for every source.

    A calendar date prints as the weekday and DD/MM/YYYY ("vie 27/11/2026"),
    a timed start adds its Madrid hour ("sáb 28/11/2026, 15:00") and the end
    date follows when it differs from the start. Without a parseable date the
    text of the source is kept, or "N/A" when there is none.
    """
    start = _event_start(event)
    if start is None:
        raw = str(event.get("date_text") or "").strip()
        return raw.replace("Del ", "").replace(" al ", " – ") if raw else "N/A"
    text = f"{_WEEKDAYS[start.weekday()]} {start.strftime('%d/%m/%Y')}"
    if start.time() != time(0, 0):
        text += f" · {start.strftime('%H:%M')}"
    end = _parse_event_date(str(event.get("end_date") or ""))
    if end and end > start:
        text += f" – {end.strftime('%d/%m/%Y')}"
    return text


def sort_events_by_start(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order events by start; the ones without a date keep their order at the end."""
    return sorted(events, key=lambda event: _event_start(event) or datetime.max)


def _when_text(event: dict[str, Any]) -> str:
    """The date and hour shown in the table: the readable local form, and how long it runs."""
    text = str(event.get("start_local") or "").strip()
    if not text:
        return _format_event_date(event)  # an older file: the rule that always applied
    start, end = _start(event), _end(event)
    if start is None or end is None:
        return text
    if end.time() == time(0, 0):
        last_day = end.date() - timedelta(days=1)  # an all-day span ends at the midnight after its last day
        return f"{text} – {last_day:%d/%m/%Y}" if last_day > start.date() else text
    if end.date() == start.date() or end - start <= _SAME_SESSION:
        return f"{text} – {end:%H:%M}"  # the same day, or a night that ends after midnight: still one session
    return f"{text} – {end:%d/%m/%Y %H:%M}"


def format_local_short(moment: datetime) -> str:
    """``sáb 28/11/2026 · 18:00``: the readable Valencia form the ETL writes too."""
    return f"{_WEEKDAYS[moment.weekday()]} {moment:%d/%m/%Y} · {moment:%H:%M}"


def _format_amount(value: float, currency: str = "EUR") -> str:
    """A price the Spanish way: ``12,5 €``, ``1.234 €``, ``15 $``."""
    whole, _, decimals = f"{value:.2f}".partition(".")
    whole = f"{int(whole):,}".replace(",", ".")
    decimals = decimals.rstrip("0")
    amount = f"{whole},{decimals}" if decimals else whole
    symbol = {"EUR": "€", "USD": "$", "GBP": "£"}.get(str(currency or "EUR").upper(), "")
    return f"{amount} {symbol}" if symbol else f"{amount} {currency}".strip()


def _truncate(text: str, limit: int = DESCRIPTION_LIMIT) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _event_cell(event: dict[str, Any], term: str = "") -> html.Div:
    """Title, description and source; the wrapper carries the first detection for valencia_state.js."""
    title = str(event.get("title") or "Sin título")
    url = str(event.get("url") or "")
    body: Any = _highlight(title, term)
    metadata = _metadata(event)
    children: list[Any] = [html.A(body, href=url, target="_blank", rel="noopener", className="fw-bold text-decoration-none text-info") if url else html.Span(body, className="fw-bold")]
    # Plain text whatever an older file holds: markup would show as tags.
    description = plain_excerpt(str(event.get("description") or ""), DESCRIPTION_LIMIT)
    if description:
        children.append(html.Div(description, className="small text-muted"))
    labels: list[Any] = []
    if metadata.get("carried_over"):
        labels.append(dbc.Badge("sin confirmar", color="secondary", pill=True, className="me-1", title="Su agenda no respondió en la última ejecución: dato de la anterior."))
    if _is_permanent(event):
        labels.append(
            dbc.Badge(
                "oferta permanente", color="secondary", pill=True, className="me-1", title="Un museo, una visita o un espectáculo que se repite todo el año: se muestra solo con «Mostrar ofertas permanentes»."
            )
        )
    source = str(metadata.get("source_label") or event.get("source") or "").strip()
    if source:
        labels.append(html.Span(f"Fuente: {source}", className="small text-muted"))
    if labels:
        children.append(html.Div(labels))
    detected = str(event.get("first_detected_at") or "")
    attributes: dict[str, Any] = {"data-valencia-detected": detected} if detected else {}
    return html.Div(children, className="wt-valencia-event", **attributes)


def _ongoing_note(event: dict[str, Any], now: datetime) -> Any:
    """``en curso hasta 20/01/2027`` for what began before today and is still on; ``finalizado`` for what is over (T-278: «Todas las fechas» lists it)."""
    if _is_past(event, now):
        return html.Span(" · finalizado", className="text-muted")
    if not _is_ongoing(event, now.date()):
        return None
    last_day = _last_day_of(event)
    return html.Span(" · en curso" + (f" hasta {last_day:%d/%m/%Y}" if last_day else ""), className="text-info")


def _when_pieces(event: dict[str, Any]) -> list[str]:
    """The moment of a row in two or three parts, each one line: the day, its hour, and how long it runs.

    A night that ends after midnight gives the day, the hour after the middle dot and the end after the dash;
    joined by a space they read as :func:`_when_text` writes them. Whether the parts wrap between them is the
    stylesheet's (``valencia_events.css``, ``valencia-when``): never but beside the calendar, where the column
    has no room.
    """
    day, dot, time = _when_text(event).partition(" · ")
    if not dot:
        day, dash, end = day.partition(" – ")
        return [day, "– " + end] if dash else [day]
    time, dash, end = time.partition(" – ")
    return [day, "· " + time] + (["– " + end] if dash else [])


def _when_cell(event: dict[str, Any], now: datetime) -> html.Div:
    parts: list[Any] = []
    for number, piece in enumerate(_when_pieces(event)):
        if number:
            parts.append(" ")
        parts.append(html.Span(piece, className="valencia-when-part"))
    return html.Div([html.Span(parts, className="valencia-when"), _ongoing_note(event, now)], className="small")


def _where_cell(event: dict[str, Any], term: str = "") -> Any:
    """The venue, its zone and the address the source prints; a dash when it names no place."""
    venue = str(event.get("venue") or "").strip()
    address = str(event.get("address") or "").strip()
    zone = str(event.get("zone") or "").strip()
    if not (venue or address or zone):
        return html.Span("—", className="text-muted")
    children: list[Any] = [html.Div(_highlight(venue, term)) if venue else html.Div("—", className="text-muted")]
    if address and address != venue:
        children.append(html.Div(_truncate(address, 80), className="small text-muted"))
    if zone:
        children.append(dbc.Badge(zone, color="secondary", pill=True, className="small"))
    return html.Div(children)


def _price_cell(event: dict[str, Any]) -> Any:
    """The price the source states; a dash when none does, never a guess."""
    value = _price(event)
    if value == 0:
        return dbc.Badge("Gratis", color="success", pill=True, className="px-2 py-1 text-uppercase small")
    if value is not None:
        currency = str(event.get("currency") or "EUR")
        top = event.get("price_max")
        text = f"{_format_amount(value, currency)} – {_format_amount(float(top), currency)}" if isinstance(top, (int, float)) and top > value else _format_amount(value, currency)
        return html.Span(text, className="text-nowrap")
    info = str(event.get("price_info") or "").strip()
    if info:
        # A text, not an amount: a short one keeps its line; a long one wraps at its spaces when the column has no room and stops at three lines (valencia_events.css), the tooltip holding it whole
        one_line = len(info) <= PRICE_TEXT_ONE_LINE_CHARS
        return html.Span(info, className="valencia-price-text small text-muted" + (" text-nowrap" if one_line else ""), title=None if one_line else info)
    return html.Span("—", className="text-muted", title="La fuente no indica el precio")


def _category_cell(event: dict[str, Any]) -> dbc.Badge:
    category = _category(event)
    return dbc.Badge(category, color=_CATEGORY_COLORS.get(category, "secondary"), pill=True, className="px-2 py-1 text-uppercase small")


def _star(event: dict[str, Any]) -> html.Button:
    """The star of a row: the garden's (T-136), a plain button ``kg_state.js`` flips; not an Input of any callback.

    The item is registered for a later toggle, as every tab that stars does; the record it saves
    names the tab and the agenda the event came from.
    """
    metadata = _metadata(event)
    item = {"title": str(event.get("title") or ""), "url": str(event.get("url") or ""), "source": str(metadata.get("source_label") or event.get("source") or "")}
    saved = saved_items.is_saved(saved_items.register_candidate(item, tab=SAVED_TAB))
    star = html.Button("★" if saved else "☆", className=f"{_STAR_CLASS} {'btn-warning' if saved else 'btn-outline-secondary'}", title="Quitar de guardados" if saved else "Guardar para luego")
    # Set after construction: Dash serializes data-* wildcards added this way.
    setattr(star, "data-kg-hash", saved_items.item_hash(item["url"], item["title"]))
    setattr(star, "data-kg-saved", "1" if saved else "0")
    setattr(star, "data-kg-store", SAVE_REQUEST_ID)
    return star


def build_events_table(events: list[dict[str, Any]], term: str = "", now: datetime | None = None) -> Any:
    """The table of one page of events: a star, then the event; an alert when the page is empty."""
    now = now or _now()
    columns = [
        {"header": "", "cell": _star, "td_kwargs": {"style": {"width": "2rem"}}},
        {"header": "Evento", "cell": lambda event: _event_cell(event, term)},
        {"header": "Cuándo", "cell": lambda event: _when_cell(event, now)},
        {"header": "Dónde", "cell": lambda event: _where_cell(event, term)},
        {"header": "Precio", "cell": _price_cell},
        {"header": "Categoría", "cell": _category_cell},
    ]
    return render_items_table(events, columns, empty_message="Ningún evento en esta página.", size="sm")


def _count_line(total: int, free: int) -> html.Div:
    """How many events the filters let through, and how many of them are free."""
    text = f"{total} eventos" if total != 1 else "1 evento"
    return html.Div([html.Strong(text), html.Span(f" · {free} gratis", className="text-muted")], className="mb-2")


def _empty_state(*, only_new: bool, last_visit: datetime | None) -> dbc.Alert:
    """What to say when nothing matches."""
    if only_new and last_visit is None:
        return dbc.Alert(
            [
                html.H5("Todavía no hay una visita anterior", className="alert-heading"),
                html.P("Este navegador aún no guardó cuándo abriste la pestaña por última vez. La próxima vez que la abras aparecerán aquí los eventos detectados desde entonces.", className="mb-0"),
            ],
            color="info",
            className="mt-3",
        )
    return dbc.Alert(
        [
            html.H5("Ningún evento con estos filtros", className="alert-heading"),
            html.P("Prueba a ampliar las fechas o a quitar algún filtro. «Limpiar filtros» los deja como al abrir la pestaña.", className="mb-0"),
        ],
        color="info",
        className="mt-3",
    )


def _no_data_alert() -> dbc.Alert:
    return dbc.Alert(
        [
            html.H4("Todavía no hay eventos de València", className="alert-heading"),
            html.P("El ETL de eventos aún no ha guardado nada. Vuelve a abrir la pestaña después de la siguiente ejecución del ciclo.", className="mb-0"),
        ],
        color="info",
    )


def _error_alert(action: str, error: Exception) -> dbc.Alert:
    return dbc.Alert([html.H5(f"No se pudo {action}", className="alert-heading"), html.P(str(error), className="mb-0 small")], color="danger", className="mt-3")


def build_new_notice(events: list[dict[str, Any]], stamp: datetime | None, now: datetime) -> tuple[Any, str]:
    """The "Nuevos desde tu última visita" notice: what to show, and the label of the button that shows the rest.

    Args:
        events: Raw event dictionaries from the repository.
        stamp: The moment of the previous visit, aware; None when this is the first one.
        now: The current moment, aware.

    Returns:
        ``(children, button_label)``: the list of the new events (at most :data:`NEW_NOTICE_LIMIT`,
        then how many more) and the label of the button that lists them all in the table; empty
        strings when there is nothing new or no earlier visit.
    """
    fresh = new_since(events, stamp, now)
    if stamp is None or not fresh:
        return "", ""
    items = []
    for event in fresh[:NEW_NOTICE_LIMIT]:
        url = str(event.get("url") or "")
        parts: list[Any] = [
            html.A(str(event.get("title") or "Sin título"), href=url, target="_blank", rel="noopener", className="text-info text-decoration-none") if url else html.Span(str(event.get("title") or "Sin título"))
        ]
        when = _when_text(event)
        if when:
            parts.append(html.Span(when, className="text-muted"))
        venue = str(event.get("venue") or "").strip()
        if venue:
            parts.append(html.Span(venue, className="text-muted"))
        if _price(event) == 0:
            parts.append(dbc.Badge("Gratis", color="success", pill=True, className="small"))
        items.append(html.Li(_join(parts, " · ")))
    more = len(fresh) - NEW_NOTICE_LIMIT
    header = html.Div([html.Span("🆕 "), html.Strong(f"Nuevos desde tu última visita: {len(fresh)} {'evento' if len(fresh) == 1 else 'eventos'}")], className="mb-2")
    children: list[Any] = [header, html.Ul(items, className="mb-0 ps-3")]
    if more > 0:
        children.append(html.Div(f"… y {more} más", className="small text-muted mt-1"))
    return children, "Ver el nuevo en la tabla" if len(fresh) == 1 else f"Ver los {len(fresh)} nuevos en la tabla"


def _join(parts: list[Any], separator: str) -> list[Any]:
    """``[a, b, c]`` with the separator between the parts that are not None."""
    joined: list[Any] = []
    for part in parts:
        if part is None:
            continue
        joined += [separator, part] if joined else [part]
    return joined


def _source_status_note() -> Any:
    """Which agendas answered in the last run and why the others did not, in one muted line; nothing without a status file.

    The ETL writes ``failed`` (the page no longer shows its listing, or the network), ``blocked``
    (the host refused) and ``empty`` (the listing is there and lists nothing, T-219); the line
    repeats the reason, and the ``detail`` of the ETL is the tooltip of the agenda.
    """
    status = load_sources_status()
    sources = [source for source in status.get("sources", []) if isinstance(source, dict)] if isinstance(status.get("sources"), list) else []
    if not sources:
        return ""
    silent: dict[str, list[dict[str, Any]]] = {reason: [] for _, reason in _SILENT_REASONS}
    empty: list[dict[str, Any]] = []
    answered = 0
    for source in sources:
        state = str(source.get("status") or "")
        if state == "ok":
            answered += 1
        elif state == "empty":
            answered += 1  # it answered: nothing is published, which is no failure
            empty.append(source)
        else:
            reason = next((reason for known, reason in _SILENT_REASONS if known == state), _SILENT_REASONS[-1][1])
            silent[reason].append(source)

    def _name(source: dict[str, Any]) -> html.Span:
        detail = str(source.get("detail") or "").strip()
        return html.Span(str(source.get("label") or "?"), title=detail) if detail else html.Span(str(source.get("label") or "?"))

    def _group(reason: str, agendas: list[dict[str, Any]], tone: str) -> html.Span:
        return html.Span([f"{reason}: ", *_join([_name(source) for source in agendas], ", ")], className=tone)

    text = f"{answered} de {len(sources)} agendas respondieron"
    updated = _parse_event_moment(status.get("updated_at"))
    if updated is not None:
        text += f" · datos del {format_local_short(_aware(updated))}"
    groups = [_group(reason, silent[reason], "text-warning") for _, reason in _SILENT_REASONS if silent[reason]]
    if empty:
        groups.append(_group(_EMPTY_REASON, empty, "text-muted"))
    if not groups:
        return html.Div(text, className="small text-muted")
    return html.Div(_join([text, *groups], " · "), className="small")


def _live_events(events: list[dict[str, Any]], now: datetime, include_permanent: bool = False) -> list[dict[str, Any]]:
    """Every event still on, permanent offers only when they are shown."""
    return [event for event in events if not _is_past(event, now) and (include_permanent or not _is_permanent(event))]


# The stylesheet's performance guard (`zz_visual_refresh.css`) stands an undrawn off-screen card in for 720 px. These
# cards are 84 to 110 px tall: until the first scroll drew them each was a blank block six times its size, and WebKit
# draws one frame after that scroll, so everything below moved up 638 px under a pointer about to click (T-266, the
# «Limpiar» click at 1366 px). Four small cards cost less to lay out than to skip: they stay out of the guard.
STAT_CARD_STYLE = {"contentVisibility": "visible"}


def _stat_cards(events: list[dict[str, Any]], now: datetime, include_permanent: bool = False) -> dbc.Row:
    """Four counts over every event still on, whatever the filters say."""
    live = _live_events(events, now, include_permanent)
    prices = [_price(event) for event in live]
    any_price = any(price is not None for price in prices)
    saturday = _window("weekend", now.date(), None, None)[0]

    def _starts(first: date, last: date) -> int:
        return sum(1 for event in live if (start := _start(event)) is not None and first <= start.date() <= last)

    # "Gratis" counts only when some source states a price: without one, a 0 would read as "nothing is free".
    stats = [
        (str(len(live)), "Eventos próximos"),
        (str(prices.count(0.0)) if any_price else "—", "Gratis" if any_price else "Gratis (sin datos de precio)"),
        (str(_starts(now.date(), now.date())), "Empiezan hoy"),
        (str(_starts(saturday, saturday + timedelta(days=1))), "Este fin de semana"),
    ]
    cards = [
        dbc.Col(
            dbc.Card(
                dbc.CardBody([html.H4(value, className="card-title mb-0"), html.P(label, className="card-text text-muted small mb-0")]),
                className="h-100 border border-secondary text-light",
                style=STAT_CARD_STYLE,
            ),
            xs=6,
            md=3,
            className="mb-3",
        )
        for value, label in stats
    ]
    return dbc.Row(cards, className="mb-3 g-3")


def _select(control_id: str, label: str, options: list[dict[str, Any]], value: Any) -> html.Div:
    return html.Div([html.Label(label, className="small text-muted mb-1", htmlFor=control_id), dbc.Select(id=control_id, options=options, value=value)])


def _date_input(control_id: str, label: str, today: date) -> html.Div:
    return html.Div([html.Label(label, className="small text-muted mb-1", htmlFor=control_id), dbc.Input(id=control_id, type="date", min=today.isoformat(), debounce=DEBOUNCE_MS)])


def _options_with_counts(counter: Counter, everything: str, *, last: str = "") -> list[dict[str, Any]]:
    """``"Todas las categorías"``, then every value with its count, the most frequent first."""
    by_count = sorted(counter.items(), key=lambda item: (-item[1], _fold(item[0])))
    if last and last in counter:
        by_count = [item for item in by_count if item[0] != last] + [(last, counter[last])]
    return [{"label": everything, "value": ALL}] + [{"label": f"{name} ({count})", "value": name} for name, count in by_count]


def _category_options(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _options_with_counts(Counter(_category(event) for event in events), "Todas las categorías")


def _zone_options(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _options_with_counts(Counter(_zone(event) for event in events), "Todas las zonas", last=NO_ZONE)


def _source_options(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``"Todas las fuentes"``, then every source by its label with its count, the most frequent first.

    The value is the key the ETL stores (``event["source"]``), stable; the label is the name the
    ETL keeps in the metadata, the most frequent one a key carries (a source renamed mid-file).
    """
    counts: dict[str, Counter[str]] = {}
    for event in events:
        key = _source(event)
        if key:
            counts.setdefault(key, Counter())[_source_label(event)] += 1
    by_count = sorted(counts.items(), key=lambda item: (-sum(item[1].values()), _fold(item[1].most_common(1)[0][0])))
    return [{"label": "Todas las fuentes", "value": ALL}] + [{"label": f"{labels.most_common(1)[0][0]} ({sum(labels.values())})", "value": key} for key, labels in by_count]


def _filters_bar(events: list[dict[str, Any]], now: datetime, include_permanent: bool = False) -> html.Div:
    """Search, dates, order, page size, category, zone, source, the four switches and the clear button.

    The counts of the options follow the permanent switch: an offer that is hidden counts nowhere.
    «Fuente» counts what the period chosen lists (T-278): the default week when the tab opens.
    """
    live = _live_events(events, now, include_permanent)
    sources = _source_options_of_range(events, now=now, period=DEFAULT_PERIOD, include_permanent=include_permanent)
    today = now.date()
    search = create_search_input(SEARCH_ID, placeholder="Nombre, lugar, categoría… (vale sin tildes)", debounce=DEBOUNCE_MS)
    search.className = ""  # inside the bar the row sets the spacing, not the group
    label = "small text-muted mb-1"
    switches = [
        dbc.Checklist(id=control_id, options=[{"label": text, "value": value}], value=[], switch=True, className="mb-0")
        for control_id, text, value in (
            (FREE_ID, "Solo gratis", FREE_VALUE),
            (ONLY_NEW_ID, "Solo los nuevos desde mi última visita", NEW_VALUE),
            (ONGOING_ID, "Incluir lo que ya ha empezado", ONGOING_VALUE),
            (SHOW_PERMANENT_ID, "Mostrar ofertas permanentes", PERMANENT_VALUE),
        )
    ]
    return html.Div(
        [
            dbc.Row(
                [
                    # One row from 1200 px (4 + 3 + 4 + 1); below, two, because "Detectados hace menos tiempo" is the longest of the orders.
                    dbc.Col([html.Label("Buscar", className=label, htmlFor=SEARCH_ID), search], xs=12, lg=6, xl=4),
                    dbc.Col(_select(PERIOD_ID, "Cuándo", PERIODS, DEFAULT_PERIOD), xs=6, lg=6, xl=3),
                    dbc.Col(_select(SORT_ID, "Orden", SORTS, DEFAULT_SORT), xs=6, lg=7, xl=4),
                    dbc.Col(_select(PER_PAGE_ID, "Por página", [{"label": str(number), "value": number} for number in PER_PAGE_OPTIONS], DEFAULT_PER_PAGE), xs=6, lg=5, xl=1),
                ],
                className="g-3 mb-2",
            ),
            html.Div(
                dbc.Row([dbc.Col(_date_input(FROM_ID, "Desde", today), xs=6, md=3), dbc.Col(_date_input(TO_ID, "Hasta", today), xs=6, md=3)], className="g-3"), id=RANGE_ROW_ID, hidden=True, className="mb-2"
            ),
            # The three selects with counts, then the switches next to the button that clears the filters.
            dbc.Row(
                [
                    dbc.Col(_select(CATEGORY_ID, "Categoría", _category_options(live), ALL), xs=12, md=4),
                    dbc.Col(_select(ZONE_ID, "Zona", _zone_options(live), ALL), xs=12, sm=6, md=4),
                    dbc.Col(_select(SOURCE_ID, "Fuente", sources, ALL), xs=12, sm=6, md=4),
                ],
                className="g-3 mb-2",
            ),
            dbc.Row(
                [
                    dbc.Col(html.Div(switches, className="d-flex flex-column gap-1"), xs=12, md=10),
                    dbc.Col(dbc.Button("Limpiar filtros", id=CLEAR_ID, color="outline-secondary", size="sm"), xs=12, md=2, className="d-flex align-items-end"),
                ],
                className="g-3",
            ),
        ],
        className="valencia-filters border rounded-3 p-3 mb-3",
    )


def _ics_button(count: int) -> dbc.Button:
    """The .ics export (T-068). The button stays in the page even with nothing to export: the controller writes its label."""
    return dbc.Button(
        f"⬇ .ics ({count})",
        id=ICS_BUTTON_ID,
        color="outline-secondary",
        size="sm",
        className="mb-3",
        disabled=count == 0,
        title="Descargar los eventos desde hoy como archivo de calendario (.ics)",
    )


def _header(ics_events: list[dict[str, Any]], ics_payload: str, *, with_payload: bool = True) -> dbc.Row:
    """Title, and the clientside .ics export (T-068): a hidden payload Div and the button, both only when there is data."""
    return dbc.Row(
        [
            dbc.Col(
                [
                    html.H2("🌆 Valencia Events", className="mb-1"),
                    html.P("Qué hacer en València los próximos días, reunido de agendas públicas: música, teatro, arte, tech, ferias, deporte y más.", className="text-muted mb-0"),
                ],
                md=8,
            ),
            dbc.Col(
                [
                    # data-* wildcard props are valid at runtime but absent from Dash's generated stubs
                    *([html.Div(id=ICS_PAYLOAD_ID, hidden=True, **{"data-events": ics_payload}), _ics_button(len(ics_events))] if with_payload else []),  # type: ignore[arg-type]
                ],
                width="auto",
                className="d-flex align-items-end ms-md-auto",
            ),
        ],
        className="mb-3 g-3",
    )


def _new_visit_box() -> html.Div:
    """The notice the server fills, and its two buttons. The whole box is hidden until the browser hands over the previous visit.

    Both buttons are always in the page (``hidden`` on the box, never removed): one is an Input of the
    controller, and a callback whose Input is missing never runs.
    """
    return html.Div(
        [
            html.Div(id=NOTICE_ID),
            html.Div(
                [
                    dbc.Button("Marcar como vistos", id=MARK_SEEN_ID, color="outline-secondary", size="sm", className="me-2", title="No volver a mostrar estos eventos como nuevos"),
                    dbc.Button("", id=SHOW_ALL_ID, color="secondary", size="sm"),
                ],
                className="mt-2",
            ),
        ],
        id=NEW_BOX_ID,
        hidden=True,
        className="valencia-new-box border-start border-4 rounded-3 p-3 mb-3",
        style={"borderColor": "#A37FFF"},
    )


def _per_page(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_PER_PAGE
    return number if number in PER_PAGE_OPTIONS else DEFAULT_PER_PAGE


def _filters(controls: dict[str, Any], last_visit: datetime | None, include_permanent: bool) -> dict[str, Any]:
    """The keyword arguments ``apply_filters`` takes for the filters as they stand, the dates apart."""
    return {
        "include_ongoing": ONGOING_VALUE in (controls[ONGOING_ID] or []),
        "category": controls[CATEGORY_ID] or ALL,
        "zone": controls[ZONE_ID] or ALL,
        "source": controls[SOURCE_ID] or ALL,
        "free_only": FREE_VALUE in (controls[FREE_ID] or []),
        "new_only": NEW_VALUE in (controls[ONLY_NEW_ID] or []),
        "last_visit": last_visit,
        "term": str(controls[SEARCH_ID] or ""),
        "include_permanent": include_permanent,
    }


def _ordered(events: list[dict[str, Any]], *, now: datetime, controls: dict[str, Any], last_visit: datetime | None, include_permanent: bool = False) -> list[dict[str, Any]]:
    """The events that pass the filters, in the order of the list, every page: what the table pages and the map marks."""
    period = controls[PERIOD_ID] or DEFAULT_PERIOD
    matched = apply_filters(events, now=now, period=period, date_from=controls[FROM_ID], date_to=controls[TO_ID], include_past=_lists_what_is_over(period), **_filters(controls, last_visit, include_permanent))
    first_day = _window(period, now.date(), controls[FROM_ID], controls[TO_ID])[0]
    return sort_events(matched, controls[SORT_ID] or DEFAULT_SORT, first_day=first_day, now=now)


def _source_options_of_range(
    events: list[dict[str, Any]], *, now: datetime, period: str | None, date_from: Any = None, date_to: Any = None, include_ongoing: bool = False, include_permanent: bool = False
) -> list[dict[str, Any]]:
    """«Fuente» from the events the date range lists (T-278): the range and its two switches, no other filter.

    The count of a source is what choosing it lists: the range, with «Incluir lo que ya ha empezado» and the switch of the
    offers as they stand. Under «Todas las fechas» what is over counts too, so a source whose events have ended can be chosen.
    """
    return _source_options(
        apply_filters(
            events, now=now, period=period or DEFAULT_PERIOD, date_from=date_from, date_to=date_to, include_ongoing=include_ongoing, include_past=_lists_what_is_over(period), include_permanent=include_permanent
        )
    )


def _view(events: list[dict[str, Any]], *, now: datetime, controls: dict[str, Any], last_visit: datetime | None, page: int, per_page: int, include_permanent: bool = False) -> tuple[list[Any], Any, int]:
    """What the results area shows for one set of filters: the count and the page, the pager, the page number."""
    only_new = NEW_VALUE in (controls[ONLY_NEW_ID] or [])
    ordered = _ordered(events, now=now, controls=controls, last_visit=last_visit, include_permanent=include_permanent)
    page_items, total_pages, page = paginate(ordered, page, per_page)
    if page_items:
        results: list[Any] = [_count_line(len(ordered), sum(1 for event in ordered if _price(event) == 0)), build_events_table(page_items, str(controls[SEARCH_ID] or ""), now)]
    elif events:
        results = [_empty_state(only_new=only_new, last_visit=last_visit)]
    else:
        results = [_no_data_alert()]
    if page_items:
        label = f"Mostrando {(page - 1) * per_page + 1}–{(page - 1) * per_page + len(page_items)} de {len(ordered)} · Página {page} de {total_pages}"
    else:
        label = "0 eventos"
    return results, pagination_controls("valencia", page, total_pages, len(page_items), len(ordered), id_prefix="valencia", label=label), page


# --- «Mapa» (T-219): the events on a map ---------------------------------------------------------------------------------


def coordinates(event: dict[str, Any]) -> tuple[float, float] | None:
    """The ``lat`` and ``lon`` the ETL geocoded into the record, as numbers in range; None without both (a file written before T-219)."""
    lat, lon = event.get("lat"), event.get("lon")
    if isinstance(lat, bool) or isinstance(lon, bool) or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    return (float(lat), float(lon)) if -90 <= lat <= 90 and -180 <= lon <= 180 else None


def map_points(ordered: list[dict[str, Any]]) -> list[html.Div]:
    """One hidden element per event with coordinates, for valencia_map.js to turn into a marker.

    The controller writes them into ``valencia-map-points``; the script reads the ``data-*`` attributes
    and builds the popup with them as text, never as mark-up: the titles come from other sites.
    ``data-basis`` is what the ETL placed the event by: its venue, its address, the pin of its own page
    (``geo_basis`` "page", T-265), or the centre of its zone (``geo_basis`` "zone"), which the script
    draws dashed and the caption counts apart. A record whose coordinates are not numbers in range
    gives no point: nothing is guessed.
    """
    points: list[html.Div] = []
    for event in ordered:
        place = coordinates(event)
        if place is None:
            continue
        venue, address = str(event.get("venue") or "").strip(), str(event.get("address") or "").strip()
        zone = str(event.get("zone") or "").strip()
        attributes: dict[str, Any] = {
            "data-lat": f"{place[0]:.6f}",
            "data-lon": f"{place[1]:.6f}",
            "data-title": str(event.get("title") or "Sin título"),
            "data-url": str(event.get("url") or ""),
            "data-when": _when_text(event),
            "data-where": venue or address or zone,
            "data-zone": zone,
            "data-category": _category(event),
            "data-color": _CATEGORY_COLORS.get(_category(event), "secondary"),
        }
        if address and address != venue:
            attributes["data-address"] = _truncate(address, 120)
        if _price(event) == 0:
            attributes["data-free"] = "1"
        if _is_permanent(event):
            attributes["data-permanent"] = "1"
        basis = _metadata(event).get("geo_basis")
        if basis in ("venue", "address", "page", "zone"):
            attributes["data-basis"] = basis
        points.append(html.Div(className="valencia-point", **attributes))
    return points


def _map_legend(points: list[html.Div]) -> list[Any]:
    """One dot per colour on the map, named by its family of categories, then the two marks of a marker: approximate, an offer.

    The dot carries the class valencia_events.css paints and valencia_map.js reads back for the markers: the
    palette lives in the stylesheet alone.
    """

    def props_of(point: html.Div) -> dict[str, Any]:
        return point.to_plotly_json()["props"]

    def item(dot_class: str, text: str) -> html.Span:
        return html.Span([html.I(className=f"valencia-map-dot {dot_class}"), html.Span(text, className="ms-1")], className="me-3")

    colours = Counter(str(props_of(point)["data-color"]) for point in points)
    legend: list[Any] = [item(f"valencia-map-tone-{colour}", label) for colour, label in _COLOR_FAMILIES if colours[colour]]
    if any(props_of(point).get("data-basis") == "zone" for point in points):
        legend.append(item("valencia-map-dot-approx", "aproximado"))
    if any("data-permanent" in props_of(point) for point in points):
        legend.append(item("valencia-map-dot-permanent", "oferta permanente"))
    return legend


def map_caption(ordered: list[dict[str, Any]], points: list[html.Div]) -> list[Any]:
    """The line over the map: how many events it shows, how many of them only approximately, how many it leaves to the list.

    Nothing matched: nothing to say (the list below explains). Events matched and none has
    coordinates: said so, the list below is still complete.
    """
    if not ordered:
        return []
    if not points:
        return [html.Span("Ninguno de estos eventos tiene coordenadas todavía: están todos en la lista de abajo.")]
    approximate = sum(1 for point in points if point.to_plotly_json()["props"].get("data-basis") == "zone")
    missing = len(ordered) - len(points)
    text = f"{len(points)} {'evento' if len(points) == 1 else 'eventos'} en el mapa"
    if approximate:
        text += f" · {approximate} aproximado{'s' if approximate != 1 else ''} (en el centro de su zona)"
    if missing:
        text += f" · {missing} sin coordenadas, solo en la lista"
    return [html.Span(text), html.Div(_map_legend(points), className="valencia-map-legend mt-1")]


# --- «Para ti» (T-219): the starred events and what starts in the chosen categories -----------------------------------------


def _choice(value: Any) -> dict[str, list[str]] | None:
    """The choice of «Para ti» as the browser holds it, ``{"categories": [...], "zones": [...]}``; None until it names a category."""
    if not isinstance(value, dict):
        return None
    raw_categories, raw_zones = value.get("categories"), value.get("zones")
    categories = [str(item) for item in raw_categories if item] if isinstance(raw_categories, list) else []
    zones = [str(item) for item in raw_zones if item] if isinstance(raw_zones, list) else []
    return {"categories": categories, "zones": zones} if categories else None


def _is_starred(event: dict[str, Any], saved: set[str]) -> bool:
    return saved_items.item_hash(str(event.get("url") or ""), str(event.get("title") or "")) in saved


def _saved_hashes() -> set[str]:
    """The hashes of the saved items, as the garden's file holds them."""
    return {str(record.get("hash")) for record in saved_items.load_saved()}


def for_you_events(events: list[dict[str, Any]], *, now: datetime, choice: dict[str, list[str]] | None, saved: set[str], include_permanent: bool = False) -> list[dict[str, Any]]:
    """The events of «Para ti», by date: the starred ones still on, and what starts in the coming days in the chosen categories.

    A starred event is the user's, whatever its category, its zone or the permanent switch: a starred
    offer stays, and the stars are listed even before a category is chosen. What is not starred
    follows the switch, must be in a chosen category, and in a chosen zone when the user narrowed the
    zones (an event without a zone matches none), and must either start within :data:`FOR_YOU_DAYS`
    or be a permanent offer while the offers are shown: an offer is on every day of that window. What
    is over is never shown.

    Args:
        events: Raw event dictionaries from the repository.
        now: The current moment, aware.
        choice: What :func:`_choice` reads, or None when nothing is chosen yet.
        saved: The hashes of the saved items.
        include_permanent: Count the permanent offers among what is on in the chosen categories.

    Returns:
        The matching events, nearest first; a new list.
    """
    if not choice or not choice.get("categories"):
        choice = None  # zones alone narrow nothing: nothing is chosen yet
    categories = set(choice["categories"]) if choice else set()
    zones = set(choice.get("zones") or []) if choice else set()
    chosen = choice is not None
    today = now.date()
    last = today + timedelta(days=FOR_YOU_DAYS - 1)
    matched = []
    for event in events:
        if _is_past(event, now):
            continue
        start = _start(event)
        starting_soon = start is not None and today <= start.date() <= last
        on_every_day = include_permanent and _is_permanent(event)
        in_choice = _category(event) in categories and (not zones or _zone(event) in zones)
        if _is_starred(event, saved) or (chosen and (starting_soon or on_every_day) and in_choice):
            matched.append(event)
    return sort_events(matched, "start", first_day=today, now=now)


def _pick_chips(group: str, options: list[dict[str, Any]], chosen: list[str]) -> list[html.Button]:
    """The chips of one group of the choice: every value with its count, the chosen ones filled; valencia_state.js hands a click over."""
    chips: list[html.Button] = []
    for option in options[1:]:  # the first option is "Todas ...", not a value
        value = str(option["value"])
        on = value in chosen
        # data-* and aria-* wildcard props are valid at runtime but absent from Dash's generated stubs.
        props: dict[str, Any] = {"data-wt-pick": group, "data-wt-value": value, "aria-pressed": on}
        chips.append(html.Button(option["label"], className="valencia-pick-chip btn btn-sm" + (" is-on" if on else ""), **props))
    return chips


def _for_you_view(events: list[dict[str, Any]], *, now: datetime, choice: dict[str, list[str]] | None, saved: set[str], page: int, per_page: int, include_permanent: bool = False) -> tuple[list[Any], Any, int]:
    """What the results area shows in «Para ti»: the chips of the choice, always at hand, and the table of the events by date.

    The view follows the choice and the stars, not the filters of the list: the panel says so. Until a
    category is chosen it asks for the choice, and lists the starred events if there are any.
    """
    live = _live_events(events, now, include_permanent)
    chosen = choice or {"categories": [], "zones": []}
    ordered = for_you_events(events, now=now, choice=choice, saved=saved, include_permanent=include_permanent)
    starred = sum(1 for event in ordered if _is_starred(event, saved))
    panels: list[Any] = []
    if choice is None:
        panels.append(
            dbc.Alert(
                [
                    html.Strong("Para ti. "),
                    f"Elige una o varias categorías (y las zonas, si quieres): aquí verás lo que empieza en los próximos {FOR_YOU_DAYS} días, además de los eventos que marques con una estrella en cualquier vista.",
                ],
                color="info",
                className="mb-3",
            )
        )
    else:
        count = f"{len(ordered)} eventos" if len(ordered) != 1 else "1 evento"
        saved_count = f"{starred} guardado" if starred == 1 else f"{starred} guardados"
        panels.append(
            html.Div(
                [
                    html.Strong("Para ti"),
                    html.Span(f" · {count} · {saved_count}", className="text-muted"),
                    html.Div("No sigue los filtros de arriba: sigue tus categorías, tus zonas y tus estrellas.", className="small text-muted"),
                ],
                className="mb-2",
            )
        )
    panels.append(
        html.Div([html.Div([html.Span("Categorías", className="small text-muted me-2"), *_pick_chips("categories", _category_options(live), chosen["categories"])], className="valencia-pick")], className="mb-2")
    )
    without_zone = sum(1 for event in live if _zone(event) == NO_ZONE)
    panels.append(
        html.Div(
            [
                html.Div([html.Span("Zonas (opcional)", className="small text-muted me-2"), *_pick_chips("zones", _zone_options(live), chosen["zones"])], className="valencia-pick"),
                html.Div(f"Al elegir zonas desaparecen los eventos sin zona ({without_zone} entre los eventos vigentes).", className="small text-muted"),
            ],
            className="mb-3",
        )
    )
    page_items, total_pages, page = paginate(ordered, page, per_page)
    if page_items:
        panels.append(build_events_table(page_items, "", now))
        label = f"Mostrando {(page - 1) * per_page + 1}–{(page - 1) * per_page + len(page_items)} de {len(ordered)} · Página {page} de {total_pages}"
    else:
        if choice is not None:
            panels.append(html.Div(f"Nada empieza en los próximos {FOR_YOU_DAYS} días en las categorías y zonas elegidas, y no hay ninguna estrella todavía.", className="text-muted my-3"))
        label = "0 eventos"
    return panels, pagination_controls("valencia", page, total_pages, len(page_items), len(ordered), id_prefix="valencia", label=label), page


# --- «Hoy en València» (T-219): the strip at the top of the tab, and the block of the Digest ----------------------------------------


def _is_new_for_a_day(event: dict[str, Any], now: datetime) -> bool:
    """Whether the ETL first saw the event less than a day ago: what the strip marks «NUEVO»."""
    detected = _first_detected(event)
    return detected is not None and now - detected < NEW_FOR_A_DAY


def _category_counts(events: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """``(category, count)`` of the events, the most frequent first."""
    return sorted(Counter(_category(event) for event in events).items(), key=lambda item: (-item[1], _fold(item[0])))


def daily_summary(events: list[dict[str, Any]], *, now: datetime, include_permanent: bool = False) -> dict[str, Any]:
    """What the strip and the Digest block show: what starts today, what starts in the next seven days, and what is new.

    "Today" and "the week" are the windows of the tab: an event is in it when it *starts* in it
    (what began earlier is the «Incluir lo que ya ha empezado» filter); what is over is never in it.

    Args:
        events: Raw event dictionaries from the repository.
        now: The current moment, aware.
        include_permanent: Count the permanent offers too.

    Returns:
        ``today`` (by the clock), ``week`` (in the order of the file), ``new`` (among the week,
        seen by the ETL less than :data:`NEW_FOR_A_DAY` ago) and the two ``*_by_category``
        counts of :func:`_category_counts`.
    """
    today = sort_events(apply_filters(events, now=now, period="today", include_permanent=include_permanent), "start", first_day=now.date(), now=now)
    week = apply_filters(events, now=now, period="week7", include_permanent=include_permanent)
    return {
        "today": today,
        "week": week,
        "new": [event for event in week if _is_new_for_a_day(event, now)],
        "today_by_category": _category_counts(today),
        "week_by_category": _category_counts(week),
    }


def _figure(count: int, label: str, counts: list[tuple[str, int]]) -> html.Div:
    """``3 eventos hoy``: the number, its label, and one chip per category with its count."""
    singular = label.replace("eventos", "evento") if count == 1 else label
    chips = html.Div([html.Span(f"{name} {number}", className="valencia-chip") for name, number in counts], className="valencia-chips")
    return html.Div([html.Div([html.Span(str(count), className="valencia-count"), html.Span(f" {singular}", className="valencia-figure-label")], className="valencia-figure"), chips if counts else None])


def _clock_text(event: dict[str, Any]) -> str:
    """``12:00``, or ``todo el día`` for an event the source dates without a clock (``start_at``, what the ETL wrote)."""
    start = _start(event)
    return start.strftime("%H:%M") if start is not None and start.time() != time(0, 0) else "todo el día"


def _new_badge() -> html.Span:
    """The pill of an event the ETL first saw in the last day; valencia_state.js gives the visits' pills the same class."""
    return html.Span("NUEVO", className="wt-valencia-new-badge", title="Detectado por el ETL en las últimas 24 horas")


def _strip_line(event: dict[str, Any], now: datetime, *, with_day: bool) -> html.Li:
    """One event of the list: the clock (or the day when nothing starts today), «NUEVO», the title, the place, the price."""
    url = str(event.get("url") or "")
    title = str(event.get("title") or "Sin título")
    parts: list[Any] = [
        html.Span(_when_text(event) if with_day else _clock_text(event), className="text-nowrap"),
        _new_badge() if _is_new_for_a_day(event, now) else None,
        html.A(title, href=url, target="_blank", rel="noopener", className="text-info text-decoration-none") if url else html.Span(title),
    ]
    venue = str(event.get("venue") or "").strip()
    if venue:
        parts.append(html.Span(venue, className="text-muted"))
    price = _price(event)
    if price == 0:
        parts.append(dbc.Badge("Gratis", color="success", pill=True, className="small"))
    elif price is not None:
        parts.append(html.Span(_format_amount(price, str(event.get("currency") or "EUR")), className="text-muted"))
    return html.Li(_join(parts, " · "), className="valencia-today-item")


def today_body(summary: dict[str, Any], *, now: datetime) -> html.Div:
    """The content of the strip, shared with the Digest block: two counts by category, how many are new, the first events of the day.

    When nothing starts today, the list shows what starts next in the week, with its day.
    """
    today, week, fresh = summary["today"], summary["week"], summary["new"]
    pool = today if today else sort_events(week, "start", first_day=now.date(), now=now)
    lines: list[Any] = [_strip_line(event, now, with_day=not today) for event in pool[:STRIP_TITLES]]
    more = len(pool) - STRIP_TITLES
    if more > 0:
        lines.append(html.Li(f"… y {more} más", className="text-muted"))
    if fresh:
        new_line: Any = html.Span(f"{len(fresh)} {'nuevo' if len(fresh) == 1 else 'nuevos'} desde ayer", className="valencia-new-count", title="Detectados por el ETL en las últimas 24 horas")
    else:
        new_line = html.Span("ninguno nuevo desde ayer", className="text-muted")
    return html.Div(
        [
            dbc.Row(
                [
                    dbc.Col(_figure(len(today), "eventos hoy", summary["today_by_category"]), xs=12, lg=5),
                    dbc.Col(_figure(len(week), "en los próximos 7 días", summary["week_by_category"]), xs=12, lg=7),
                ],
                className="g-3",
            ),
            html.Div(new_line, className="small mt-2"),
            html.Ul(lines, className="valencia-today-list mb-0") if lines else html.Div("Nada empieza en los próximos siete días.", className="text-muted mt-2 mb-0"),
        ]
    )


def _today_strip(events: list[dict[str, Any]], now: datetime) -> html.Div:
    """«Hoy en València» at the top of the tab: its header with the «Ver hoy» button (rendered once), and its body (re-rendered by the controller)."""
    return html.Div(
        [
            # The day under the title, the button at the right: the header holds on one row down to 320 px.
            html.Div(
                [
                    html.Div(
                        [
                            html.Div([html.Span("📅 ", className="me-1"), html.Strong("Hoy en València")]),
                            html.Div(f"{_WEEKDAYS_LONG[now.weekday()]} {now:%d/%m/%Y}", className="text-muted small"),
                        ]
                    ),
                    dbc.Button("Ver hoy", id=TODAY_ID, color="outline-secondary", size="sm", className="ms-auto text-nowrap", title="Ver en la tabla los eventos que empiezan hoy"),
                ],
                className="d-flex align-items-center gap-2 mb-2",
            ),
            html.Div(today_body(daily_summary(events, now=now), now=now), id=STRIP_ID),
        ],
        className="valencia-today border rounded-3 p-3 mb-3",
    )


# --- The calendar (T-219): the month view, and the list of a day next to it ------------------------------------------------------------


def span_days(event: dict[str, Any]) -> tuple[date, date] | None:
    """The first and the last day an event is on; None when it has no date.

    A span (an exhibition, a fair) runs from its first to its last day; an event the source dates
    without an end lasts its day; a night that ends after midnight is still one day, the one it
    begins on, as in the table (:data:`_SAME_SESSION`).
    """
    start = _start(event)
    if start is None:
        return None
    first = start.date()
    last = _last_day_of(event)
    end = _end(event)
    if last is None or last <= first or (end is not None and end.time() != time(0, 0) and end - start <= _SAME_SESSION):
        return first, first
    return first, last


def month_days(month: date) -> list[date]:
    """The days of the grid of ``month`` (its first day): :data:`CAL_WEEKS` weeks from the Monday of the week of the first."""
    monday = month - timedelta(days=month.weekday())
    return [monday + timedelta(days=offset) for offset in range(7 * CAL_WEEKS)]


def parse_month(value: Any) -> date | None:
    """``"2026-11"``, as the month store holds it: the first day of the month, or None."""
    parts = str(value or "").split("-")
    if len(parts) != 2 or not all(part.isdigit() for part in parts) or not 1 <= int(parts[1]) <= 12:
        return None
    try:
        return date(int(parts[0]), int(parts[1]), 1)
    except ValueError:
        return None


def shift_month(month: date, step: int) -> date:
    """The month ``step`` months after (or before) ``month``: its first day."""
    index = month.month - 1 + step
    return date(month.year + index // 12, index % 12 + 1, 1)


def _chosen_day(controls: dict[str, Any]) -> date | None:
    """The day the filters single out: a custom range of one day (what a click on the calendar sets)."""
    if controls[PERIOD_ID] != "custom":
        return None
    first, last = _parse_event_date(str(controls[FROM_ID] or "")), _parse_event_date(str(controls[TO_ID] or ""))
    return first.date() if first is not None and last is not None and first == last else None


def month_events(events: list[dict[str, Any]], *, now: datetime, month: date, controls: dict[str, Any], last_visit: datetime | None, include_permanent: bool = False) -> dict[date, list[dict[str, Any]]]:
    """Which events are on each day of the grid of ``month``, by the clock.

    The days follow the filters that are not dates (category, zone, source, search, free, new, the
    permanent switch): the calendar is the map of the month for what the list would match, whatever
    period the list shows. An event is on every day of its span, what began earlier included; what
    is over is on no day.

    Args:
        events: Raw event dictionaries from the repository.
        now: The current moment, aware.
        month: The first day of the month shown.
        controls: The filters as they stand.
        last_visit: The moment of the previous visit, aware.
        include_permanent: Put the permanent offers on the grid too.

    Returns:
        The events of each day that has any: what starts that day by the clock, then what began
        earlier (:func:`_day_key`); a day without events has no key.
    """
    # What began earlier is on the grid on every day it is still on: the «Incluir lo que ya ha empezado» box is for the list alone.
    matched = apply_filters(events, now=now, period="all", **{**_filters(controls, last_visit, include_permanent), "include_ongoing": True})
    on_day: dict[date, list[dict[str, Any]]] = {}
    for event in matched:
        span = span_days(event)
        if span is None:
            continue
        for day in month_days(month):
            if span[0] <= day <= span[1]:
                on_day.setdefault(day, []).append(event)
    for day, listing in on_day.items():
        listing.sort(key=lambda event: _day_key(event, day))
    return on_day


def _day_key(event: dict[str, Any], day: date) -> tuple[int, datetime, datetime]:
    """The order of a day: what starts that day first, by the clock; then what began earlier, the ones closing first (as the table).

    With the earliest start first, every day of a month listed the same three long-running exhibitions.
    """
    start = _start(event) or _FAR_FUTURE
    if start.date() == day:
        return (0, start, start)
    return (1, _end(event) or start, start)


def _clock_short(event: dict[str, Any]) -> str:
    """``19:00`` for a timed event, ``""`` for one dated by the day (the grid prints the clock only when there is one)."""
    start = _start(event)
    return start.strftime("%H:%M") if start is not None and start.time() != time(0, 0) else ""


def _day_body(day: date, listing: list[dict[str, Any]]) -> list[Any]:
    """What a day shows: its number; from 768 px up to :data:`CAL_TITLES` titles; below, a dot per category and the count."""
    titles: list[html.Span] = []
    for event in listing[:CAL_TITLES]:
        text = f"{_clock_short(event)} {event.get('title') or 'Sin título'}".strip()
        titles.append(html.Span(text, className="valencia-cal-title", title=str(event.get("title") or "")))
    if (more := len(listing) - CAL_TITLES) > 0:
        titles.append(html.Span(f"+{more} más", className="valencia-cal-more"))
    body: list[Any] = [html.Span(str(day.day), className="valencia-cal-number")]
    if listing:
        dots = [html.Span(className=f"valencia-cal-dot bg-{_CATEGORY_COLORS.get(category, 'secondary')}") for category, _ in _category_counts(listing)[:4]]
        body.append(html.Div(titles, className="valencia-cal-titles"))
        body.append(html.Div([*dots, html.Span(str(len(listing)), className="valencia-cal-count")], className="valencia-cal-dots"))
    return body


def calendar(events: list[dict[str, Any]], *, month: date, now: datetime, controls: dict[str, Any], last_visit: datetime | None, include_permanent: bool = False) -> html.Div:
    """The grid of ``month``: the heads of the weekdays, then a button per day.

    The days of the neighbouring months that complete the weeks are shown, not clickable. Today
    carries ``valencia-cal-today``, the day the filters single out ``valencia-cal-selected``. A
    button carries its day in ``data-day``: valencia_state.js hands it to :data:`DAY_STORE_ID`.
    """
    on_day = month_events(events, now=now, month=month, controls=controls, last_visit=last_visit, include_permanent=include_permanent)
    today, selected = now.date(), _chosen_day(controls)
    cells: list[Any] = [html.Div(name, className="valencia-cal-dow") for name in _WEEKDAYS]
    for day in month_days(month):
        listing = on_day.get(day, [])
        inside = day.month == month.month
        classes = "valencia-cal-day" + ("" if inside else " valencia-cal-out") + (" valencia-cal-today" if day == today else "") + (" valencia-cal-selected" if day == selected else "")
        body = _day_body(day, listing)
        if not inside:
            cells.append(html.Div(body, className=classes))
            continue
        count = f"{len(listing)} {'evento' if len(listing) == 1 else 'eventos'}"
        label = f"{_WEEKDAYS_LONG[day.weekday()]} {day.day} de {_MONTHS[day.month - 1]}: {count}"
        # data-* and aria-* wildcard props are valid at runtime but absent from Dash's generated stubs.
        button_props: dict[str, Any] = {"title": label, "aria-label": label, "data-day": day.isoformat()}
        cells.append(html.Button(body, className=classes, **button_props))
    return html.Div(cells, className="valencia-cal-grid")


def _calendar_box() -> dbc.Col:
    """The calendar column: the navigation of the months and the grid; hidden unless the calendar view is chosen.

    The three buttons stay in the page in every view, hidden with the column: they are Inputs of
    the controller, and a callback whose Input is missing never runs.
    """
    return dbc.Col(
        [
            html.Div(
                [
                    dbc.Button("‹", id=CAL_PREV_ID, color="outline-secondary", size="sm", className="px-2", title="Mes anterior"),
                    html.Span(id=CAL_LABEL_ID, className="valencia-cal-label flex-grow-1 text-center"),
                    dbc.Button("Hoy", id=CAL_TODAY_ID, color="outline-secondary", size="sm", title="El mes en curso, y en la lista los eventos de hoy"),
                    dbc.Button("›", id=CAL_NEXT_ID, color="outline-secondary", size="sm", className="px-2", title="Mes siguiente"),
                ],
                className="d-flex align-items-center gap-2 mb-2",
            ),
            html.Div(id=CAL_GRID_ID),
        ],
        id=CAL_COL_ID,
        className=CAL_COL_HIDDEN,
    )


def _map_box() -> dbc.Col:
    """The map column: the line that counts the markers, the map, the notice of a map that could not load, the points.

    The element Leaflet draws in is in the page from the start and no callback writes to it: a
    script keeps the map instance there. The points are the only thing the controller replaces,
    and the caption; the column shows in the map view alone. Nothing here loads anything until
    valencia_map.js sees the column shown: a user of the list never asks for Leaflet.
    """
    return dbc.Col(
        [
            html.Div(id=MAP_CAPTION_ID, className="small text-muted mb-2"),
            html.Div(id=MAP_ID, className="valencia-map d-none"),
            html.Div(id=MAP_OUTSIDE_ID, className="small text-muted mt-2", hidden=True),
            html.Div("El mapa no se ha podido cargar. La lista de abajo muestra los mismos eventos.", id=MAP_NOTICE_ID, className="small text-muted mb-2", hidden=True),
            html.Div(id=MAP_POINTS_ID, className="d-none"),
        ],
        id=MAP_COL_ID,
        className=MAP_COL_HIDDEN,
    )


def _view_switch() -> html.Div:
    """«Lista», «Calendario», «Para ti» or «Mapa»: a radio group that reads as a button group (the ``btn-check`` pattern of Bootstrap).

    The label stands on the line of the group; on a phone the group wraps, and the stylesheet puts the label
    on a line of its own above it (``valencia-view-row``, ``valencia-view-label``).
    """
    return html.Div(
        [
            html.Span("Vista", className="small text-muted me-2 valencia-view-label"),
            dbc.RadioItems(
                id=VIEW_ID, options=VIEWS, value=LIST_VIEW, inline=True, className="btn-group btn-group-sm valencia-views", input_class_name="btn-check", label_class_name="btn btn-outline-secondary"
            ),
        ],
        className="d-flex align-items-center mb-2 valencia-view-row",
    )


def render_valencia_events_tab() -> html.Div:
    """Return the default view of the tab; called every time it is selected.

    Rendered with the opening state: permanent offers hidden, 25 per page. When the browser
    remembers otherwise, ``valencia_state.js`` hands it over through ``valencia-prefs`` and the
    controller renders the remembered state.
    """
    try:
        events = sort_events_by_start(load_valencia_events())
        now = _now()
        ics_events = _exportable_upcoming_events(events, now)
        ics_payload = json.dumps(_build_ics_payload(ics_events), ensure_ascii=False, separators=(",", ":"))
        if not events:
            return html.Div([_header([], "", with_payload=False), _no_data_alert()], className="p-4")
        results, pager, page = _view(events, now=now, controls=DEFAULT_CONTROLS, last_visit=None, page=1, per_page=DEFAULT_PER_PAGE)
        return html.Div(
            [
                _header(ics_events, ics_payload),
                _source_status_note(),
                _today_strip(events, now),
                _new_visit_box(),
                html.Div(_stat_cards(events, now), id=STATS_ID),
                _filters_bar(events, now),
                _view_switch(),
                # The list, full width; or, in the calendar view, the calendar on the left and the list of a day on the
                # right: the controller swaps the two classes. Below 992 px the calendar stacks above the list. In the
                # map view the map takes the whole row and the list follows below it.
                dbc.Row([_calendar_box(), _map_box(), dbc.Col(html.Div(results, id=RESULTS_ID), id=RESULTS_COL_ID, className=RESULTS_COL_WIDE)], className="g-3 mb-2"),
                html.Div(pager, id=PAGER_ID),
                dcc.Store(id=PAGE_STORE_ID, data=page),
                dcc.Store(id=LAST_VISIT_ID),
                dcc.Store(id=PREFS_ID),
                dcc.Store(id=CAL_MONTH_ID),
                dcc.Store(id=DAY_STORE_ID),
                # The stars: kg_state.js writes a click to the store and reads the answer in the hidden span
                # (the contract of the garden, T-136). A store of the tab's own: the garden's is not in the page.
                dcc.Store(id=SAVE_REQUEST_ID),
                html.Span(id=SAVE_OUTCOME_ID, hidden=True, className="wt-save-outcome"),
            ],
            className="p-4",
        )
    except Exception as e:
        logger.error(f"Error rendering Valencia events tab: {e}")
        return html.Div([dbc.Alert(f"Error al cargar los eventos de València: {e!s}", color="danger")], className="p-4")


def _visit_stamp(data: Any) -> datetime | None:
    """The moment valencia_state.js hands over through the store: ``{"stamp": ISO, "n": n}``."""
    raw = data.get("stamp") if isinstance(data, dict) else data
    moment = _parse_event_moment(raw)
    return _aware(moment) if moment is not None else None


def _remembered(data: Any) -> dict[str, Any]:
    """What valencia_state.js hands over through the preferences store: ``{"show_permanent": bool, "per_page": int, "view": str, "for_you": dict, "n": n}``.

    Only the keys that are present are remembered, a page size that is not one of the choices (or is
    the default) is not, and so is the list view, the one the tab opens with: an empty dict means
    "nothing to restore". The choice of «Para ti» is kept as far as it names a category (:func:`_choice`).
    """
    if not isinstance(data, dict):
        return {}
    remembered: dict[str, Any] = {}
    if "show_permanent" in data:
        remembered["show_permanent"] = bool(data["show_permanent"])
    if "per_page" in data and (size := _per_page(data["per_page"])) != DEFAULT_PER_PAGE:
        remembered["per_page"] = size
    if data.get("view") in _VIEW_VALUES and data["view"] != LIST_VIEW:
        remembered["view"] = data["view"]
    if choice := _choice(data.get("for_you")):
        remembered["for_you"] = choice
    return remembered


def _plan(triggered: Any, clicks: dict[str, Any], search_clear: Any, current_page: Any) -> tuple[int, dict[str, Any] | None]:
    """The page to show and, when a button asks for it, the filters to apply.

    ``clicks`` holds the ``n_clicks`` of every button that sets the filters: a button that was only
    rendered (no click yet) is not a user action.

    Raises:
        PreventUpdate: When the call is not a user action (a button shown, not clicked).
    """
    if not dash.ctx.triggered:
        raise PreventUpdate
    page = int(current_page or 1)
    if triggered in (PREV_ID, NEXT_ID):
        if not clicks.get(triggered):
            raise PreventUpdate
        return page + (1 if triggered == NEXT_ID else -1), None
    for button, view in ((CLEAR_ID, DEFAULT_CONTROLS), (SHOW_ALL_ID, NEW_VIEW_CONTROLS), (TODAY_ID, TODAY_VIEW_CONTROLS), (CAL_TODAY_ID, TODAY_VIEW_CONTROLS)):
        if triggered == button:
            if not clicks.get(button):
                raise PreventUpdate
            return 1, {**view}
    if triggered == SEARCH_CLEAR_ID and not search_clear:
        raise PreventUpdate
    if triggered in (CAL_PREV_ID, CAL_NEXT_ID):
        if not clicks.get(triggered):
            raise PreventUpdate
        return page, None  # the calendar moves a month; the list stays where it is
    return 1, None  # any filter changed: back to the first page


def _clicked_day(triggered: Any, picked: Any) -> str | None:
    """The ISO day of the calendar button that was clicked; None when the call is not a day click.

    ``picked`` is what valencia_state.js hands over through :data:`DAY_STORE_ID`: ``{"day": "YYYY-MM-DD", "n": n}``.

    Raises:
        PreventUpdate: When the store fired without a day the calendar can show.
    """
    if triggered != DAY_STORE_ID:
        return None
    day = _parse_event_date(str(picked.get("day") or "")) if isinstance(picked, dict) else None
    if day is None:
        raise PreventUpdate
    return day.date().isoformat()


def _month_shown(stored: Any, controls: dict[str, Any], today: date) -> date:
    """The month the calendar shows (its first day): the one it was last set to, else that of a custom range, else the current one."""
    month = parse_month(stored)
    if month is not None:
        return month
    if controls[PERIOD_ID] == "custom" and (first := _parse_event_date(str(controls[FROM_ID] or ""))) is not None:
        return first.date().replace(day=1)
    return today.replace(day=1)


def _side_panels(events: list[dict[str, Any]], now: datetime, include_permanent: bool) -> tuple[dbc.Row, list[dict[str, Any]], list[dict[str, Any]]]:
    """What depends on whether the permanent offers are shown and on nothing else: the cards and the counts of the category and the zone.

    The counts of «Fuente» depend on the date range too (T-278): the controller builds them, see :func:`_source_options_of_range`.
    """
    live = _live_events(events, now, include_permanent)
    return _stat_cards(events, now, include_permanent), _category_options(live), _zone_options(live)


def _ics_state(events: list[dict[str, Any]], now: datetime, include_permanent: bool) -> tuple[str, str]:
    """The label of the .ics button and the payload it exports, for the offers shown or hidden."""
    exportable = _exportable_upcoming_events(events, now, include_permanent=include_permanent)
    return f"⬇ .ics ({len(exportable)})", json.dumps(_build_ics_payload(exportable), ensure_ascii=False, separators=(",", ":"))


def register_valencia_events_callbacks(app: Dash) -> None:
    """Wire the tab: one controller for the table and the filters, one callback for the "new since your last visit" notice, one for the stars.

    The controller also answers the preferences store (one call for every choice the browser remembers:
    the permanent switch, the page size, the view and the choice of «Para ti») and, when the permanent
    offers are shown or hidden, re-renders what depends on it: the strip, the cards, the counts of the
    selects and the .ics export. The counts of «Fuente» follow the date range too (T-278): they are
    built again whenever the period or the two dates move. The «Ver hoy» button of the strip sets the
    filters of the table. In the calendar view it renders the month, moves the months with the three
    buttons of the calendar, and filters the list to the day that valencia_state.js hands over through
    the store of the picked day. In the map view it writes the points valencia_map.js marks, and the line
    that counts them, with the list unchanged under the map. In «Para ti» it renders what the choice and
    the saved items give, whatever the filters. The stars are the garden's (T-136): kg_state.js writes
    the click to the store and reads the answer.
    """

    @app.callback(
        Output(RESULTS_ID, "children"),
        Output(PAGER_ID, "children"),
        Output(PAGE_STORE_ID, "data"),
        Output(SEARCH_ID, "value"),
        Output(PERIOD_ID, "value"),
        Output(FROM_ID, "value"),
        Output(TO_ID, "value"),
        Output(RANGE_ROW_ID, "hidden"),
        Output(CATEGORY_ID, "value"),
        Output(ZONE_ID, "value"),
        Output(SOURCE_ID, "value"),
        Output(FREE_ID, "value"),
        Output(ONLY_NEW_ID, "value"),
        Output(ONGOING_ID, "value"),
        Output(SORT_ID, "value"),
        Output(SHOW_PERMANENT_ID, "value"),
        Output(PER_PAGE_ID, "value"),
        Output(STATS_ID, "children"),
        Output(CATEGORY_ID, "options"),
        Output(ZONE_ID, "options"),
        Output(SOURCE_ID, "options"),
        Output(ICS_BUTTON_ID, "children"),
        Output(ICS_PAYLOAD_ID, "data-events"),
        Output(STRIP_ID, "children"),
        Output(VIEW_ID, "value"),
        Output(CAL_COL_ID, "className"),
        Output(RESULTS_COL_ID, "className"),
        Output(CAL_LABEL_ID, "children"),
        Output(CAL_GRID_ID, "children"),
        Output(CAL_MONTH_ID, "data"),
        Output(MAP_COL_ID, "className"),
        Output(MAP_POINTS_ID, "children"),
        Output(MAP_CAPTION_ID, "children"),
        Input(SEARCH_ID, "value"),
        Input(SEARCH_CLEAR_ID, "n_clicks"),
        Input(PERIOD_ID, "value"),
        Input(FROM_ID, "value"),
        Input(TO_ID, "value"),
        Input(CATEGORY_ID, "value"),
        Input(ZONE_ID, "value"),
        Input(SOURCE_ID, "value"),
        Input(FREE_ID, "value"),
        Input(ONLY_NEW_ID, "value"),
        Input(ONGOING_ID, "value"),
        Input(SORT_ID, "value"),
        Input(SHOW_PERMANENT_ID, "value"),
        Input(PREFS_ID, "data"),
        Input(PER_PAGE_ID, "value"),
        Input(PREV_ID, "n_clicks"),
        Input(NEXT_ID, "n_clicks"),
        Input(CLEAR_ID, "n_clicks"),
        Input(SHOW_ALL_ID, "n_clicks"),
        Input(TODAY_ID, "n_clicks"),
        Input(VIEW_ID, "value"),
        Input(CAL_PREV_ID, "n_clicks"),
        Input(CAL_TODAY_ID, "n_clicks"),
        Input(CAL_NEXT_ID, "n_clicks"),
        Input(DAY_STORE_ID, "data"),
        State(PAGE_STORE_ID, "data"),
        State(LAST_VISIT_ID, "data"),
        State(CAL_MONTH_ID, "data"),
        prevent_initial_call=True,
    )
    def update_results(
        search,
        search_clear,
        period,
        date_from,
        date_to,
        category,
        zone,
        source,
        free,
        only_new,
        ongoing,
        sort_by,
        show_permanent,
        prefs,
        per_page,
        prev_clicks,
        next_clicks,
        clear_clicks,
        show_all_clicks,
        today_clicks,
        chosen_view,
        cal_prev,
        cal_today,
        cal_next,
        day_picked,
        current_page,
        last_visit,
        month_stored,
    ):
        """Rebuild the results for the filters as they stand. ``Limpiar filtros`` and the notice's button also reset the controls.

        The switch of the permanent offers, the page size and the view are preferences, not filters:
        ``Limpiar filtros`` leaves them, and the preferences store sets the three.
        """
        unchanged = dash.no_update
        # The "x" of the search box empties the term; the box itself holds it still.
        search_cleared = dash.ctx.triggered_id == SEARCH_CLEAR_ID
        triggered = dash.ctx.triggered_id
        shown_switch = list(show_permanent or [])
        size = _per_page(per_page)
        view = chosen_view if chosen_view in _VIEW_VALUES else LIST_VIEW
        remembered = _remembered(prefs)  # what the browser hands over through the preferences store
        clicks = {PREV_ID: prev_clicks, NEXT_ID: next_clicks, CLEAR_ID: clear_clicks, SHOW_ALL_ID: show_all_clicks, TODAY_ID: today_clicks, CAL_PREV_ID: cal_prev, CAL_TODAY_ID: cal_today, CAL_NEXT_ID: cal_next}
        try:
            day = _clicked_day(triggered, day_picked)  # None, or the day of the calendar that was clicked
            page, new_controls = _plan(triggered, clicks, search_clear, current_page)
            # The filters as they stand.
            standing = {
                SEARCH_ID: "" if search_cleared else (search or ""),
                PERIOD_ID: period or DEFAULT_PERIOD,
                FROM_ID: date_from,
                TO_ID: date_to,
                CATEGORY_ID: category or ALL,
                ZONE_ID: zone or ALL,
                SOURCE_ID: source or ALL,
                FREE_ID: list(free or []),
                ONLY_NEW_ID: list(only_new or []),
                ONGOING_ID: list(ongoing or []),
                SORT_ID: sort_by or DEFAULT_SORT,
                SHOW_PERMANENT_ID: shown_switch,
            }
            if triggered == PREFS_ID:
                if not remembered or (set(remembered) == {"for_you"} and view != FOR_YOU_VIEW):
                    raise PreventUpdate  # nothing remembered that changes what the tab shows
                page = 1
                # The filters are as they stand; only what the browser remembers changes.
                shown_switch = [PERMANENT_VALUE] if remembered.get("show_permanent") else []
                size = remembered.get("per_page", size)
                view = remembered.get("view", view)
                standing[SHOW_PERMANENT_ID] = shown_switch
            if day is not None:
                # A day of the calendar: the list shows that day, with what began earlier and is still on; the other filters stay.
                page, new_controls = 1, {**standing, PERIOD_ID: "custom", FROM_ID: day, TO_ID: day, ONGOING_ID: [ONGOING_VALUE]}
            controls = {**new_controls, SHOW_PERMANENT_ID: shown_switch} if new_controls is not None else standing
            events = load_valencia_events()
            now = _now()
            month = _month_shown(month_stored, controls, now.date())
            if triggered in (CAL_PREV_ID, CAL_NEXT_ID):
                month = shift_month(month, 1 if triggered == CAL_NEXT_ID else -1)
            elif triggered in (CAL_TODAY_ID, TODAY_ID):
                month = now.date().replace(day=1)
            include_permanent = PERMANENT_VALUE in controls[SHOW_PERMANENT_ID]
            visit = _visit_stamp(last_visit)
            # «Fuente» follows the date range (T-278): its options are built again when the range moves, with the two switches that
            # decide what it lists, and when a button sets the controls again. A source the range no longer lists leaves the filter: the
            # select could not show the choice, and the list would answer nothing.
            sources: Any = unchanged
            source_left = False
            if new_controls is not None or triggered in (PERIOD_ID, FROM_ID, TO_ID, ONGOING_ID, DAY_STORE_ID, SHOW_PERMANENT_ID, PREFS_ID):
                sources = _source_options_of_range(
                    events,
                    now=now,
                    period=controls[PERIOD_ID],
                    date_from=controls[FROM_ID],
                    date_to=controls[TO_ID],
                    include_ongoing=ONGOING_VALUE in (controls[ONGOING_ID] or []),
                    include_permanent=include_permanent,
                )
                if controls[SOURCE_ID] != ALL and controls[SOURCE_ID] not in {option["value"] for option in sources}:
                    controls[SOURCE_ID] = ALL
                    source_left = True
            if view == FOR_YOU_VIEW:
                # «Para ti» follows the choice the browser remembers and the stars, not the filters of the list.
                results, pager, page = _for_you_view(events, now=now, choice=remembered.get("for_you"), saved=_saved_hashes(), page=page, per_page=size, include_permanent=include_permanent)
            else:
                results, pager, page = _view(events, now=now, controls=controls, last_visit=visit, page=page, per_page=size, include_permanent=include_permanent)
                # The map marks what the list pages: the same filters, the same order, every page.
                marked = _ordered(events, now=now, controls=controls, last_visit=visit, include_permanent=include_permanent) if view == MAP_VIEW else []
            # What depends on the switch is re-rendered only when the switch moved: the browser holds the rest.
            if triggered in (SHOW_PERMANENT_ID, PREFS_ID):
                stats, category_options, zone_options = _side_panels(events, now, include_permanent)
                button, payload = _ics_state(events, now, include_permanent)
                strip = today_body(daily_summary(events, now=now, include_permanent=include_permanent), now=now)
                panels: tuple[Any, ...] = (stats, category_options, zone_options, sources, button, payload, strip)
            else:
                panels = (unchanged, unchanged, unchanged, sources, unchanged, unchanged, unchanged)
            # The calendar is rendered only in its view; in the list view its column is hidden and the list takes the row.
            if view == CALENDAR_VIEW:
                cal_col: Any = CAL_COL_CLASSES
                results_col: Any = RESULTS_COL_CLASSES
                cal_label: Any = f"{_MONTHS[month.month - 1]} {month.year}"
                cal_grid: Any = calendar(events, month=month, now=now, controls=controls, last_visit=visit, include_permanent=include_permanent)
            else:
                cal_col, results_col, cal_label, cal_grid = CAL_COL_HIDDEN, RESULTS_COL_WIDE, unchanged, unchanged
            # The map column shows in its view alone, with the list under it at full width; the points travel with it.
            if view == MAP_VIEW:
                map_col: Any = MAP_COL_CLASSES
                points = map_points(marked)
                map_out: tuple[Any, Any] = (points, map_caption(marked, points))
            else:
                map_col, map_out = MAP_COL_HIDDEN, (unchanged, unchanged)
        except PreventUpdate:
            raise
        except Exception as exc:  # show the failure in the tab instead of breaking the app
            logger.exception("Valencia events: the results could not be rebuilt")
            return (_error_alert("actualizar la lista de eventos", exc), *([unchanged] * 32))
        # A filter change leaves the controls as they are; the buttons set them back, the preferences store sets the switch, the page size and the view.
        shown = [unchanged] * 11 if new_controls is None else [controls[key] for key in (SEARCH_ID, PERIOD_ID, FROM_ID, TO_ID, CATEGORY_ID, ZONE_ID, SOURCE_ID, FREE_ID, ONLY_NEW_ID, ONGOING_ID, SORT_ID)]
        if search_cleared:
            shown[0] = ""
        if source_left:
            shown[6] = ALL  # the source the range no longer lists: «Todas las fuentes»
        switch = controls[SHOW_PERMANENT_ID] if triggered == PREFS_ID and "show_permanent" in remembered else unchanged
        size_out = size if triggered == PREFS_ID and "per_page" in remembered else unchanged
        view_out = view if triggered == PREFS_ID and "view" in remembered else unchanged
        # The month is written when a button moved it; «Hoy» and «Ver hoy» bring it back to the current one.
        month_out = month.strftime("%Y-%m") if triggered in (CAL_PREV_ID, CAL_NEXT_ID, CAL_TODAY_ID, TODAY_ID) else unchanged
        return results, pager, page, *shown[:4], controls[PERIOD_ID] != "custom", *shown[4:], switch, size_out, *panels, view_out, cal_col, results_col, cal_label, cal_grid, month_out, map_col, *map_out

    @app.callback(
        Output(NOTICE_ID, "children"),
        Output(NEW_BOX_ID, "hidden"),
        Output(SHOW_ALL_ID, "children"),
        Input(LAST_VISIT_ID, "data"),
        prevent_initial_call=True,
    )
    def update_new_notice(last_visit: Any) -> tuple[Any, ...]:
        """List the events first detected after the visit the browser hands over; "Marcar como vistos" hands over now."""
        stamp = _visit_stamp(last_visit)
        try:
            notice, label = build_new_notice(load_valencia_events(), stamp, _now())
        except Exception as exc:  # show the failure in the tab instead of breaking the app
            logger.exception("Valencia events: the notice could not be built")
            return _error_alert("calcular los eventos nuevos", exc), False, dash.no_update
        if not notice:
            return "", True, dash.no_update
        return notice, False, label

    @app.callback(
        Output(SAVE_OUTCOME_ID, "children"),
        Input(SAVE_REQUEST_ID, "data"),
        prevent_initial_call=True,
    )
    def toggle_saved_item(request: Any) -> Any:
        """Persist a star click ``kg_state.js`` sends; answer ``n|hash|saved`` for the script to apply to every star of the item.

        The saved file wins over the registry of the render (the record there is complete); a hash the page never
        showed toggles nothing, and the answer says so.
        """
        if not isinstance(request, dict) or not request.get("hash"):
            raise PreventUpdate
        h = str(request["hash"])
        try:
            record = saved_items.lookup_candidate(h)
            saved = saved_items.toggle_saved(record) if record is not None else saved_items.is_saved(h)
        except Exception:  # the star stays as the file says
            logger.exception(f"Valencia events: the star {h} could not be toggled")
            saved = saved_items.is_saved(h)
        return f"{request.get('n')}|{h}|{int(saved)}"


# --- the clientside .ics export (T-068) -------------------------------------------------------------


def _exportable_upcoming_events(events: list[dict[str, Any]], now: datetime, include_permanent: bool = False) -> list[dict[str, Any]]:
    """Return the events eligible for the .ics export: parseable start date today or later.

    Whatever the filters of the tab show, the calendar export keeps every
    future event ("from today", no upper cutoff). Events whose start_date
    cannot be parsed are skipped (they cannot become VEVENTs), and so are the
    permanent offers while the switch hides them (a year-long entry would sit
    on every day of the calendar, T-219).

    Args:
        events: Raw event dictionaries from the repository.
        now: Reference datetime; events dated before its day are excluded.
        include_permanent: Export the permanent offers too.

    Returns:
        List of event dictionaries, original order preserved.
    """
    # Compared day by day: ``now`` may be aware (the tab's clock) and the parsed date never is.
    today = now.date()
    exportable: list[dict[str, Any]] = []
    for event in events:
        if not include_permanent and _is_permanent(event):
            continue
        parsed = _parse_event_date(str(event.get("start_date") or ""))
        if parsed is not None and parsed.date() >= today:
            exportable.append(event)
    return exportable


def _build_ics_payload(events: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Build the compact JSON payload consumed by the clientside .ics exporter.

    Only the fields the JS VCALENDAR builder needs are kept so the embedded
    data-events attribute stays small. The location prefers the extracted
    venue name (T-080), falling back to the event location or metadata
    (venue/location keys) when present.

    Args:
        events: Exportable event dictionaries (already filtered to upcoming).

    Returns:
        List of dicts with title/start_date/end_date/url and, when available,
        location.
    """
    payload: list[dict[str, str]] = []
    for event in events:
        metadata = event.get("metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        location = str(event.get("venue") or event.get("location") or metadata.get("venue") or metadata.get("location") or "")
        item = {
            "title": str(event.get("title") or "Untitled"),
            "start_date": str(event.get("start_date") or ""),
            "end_date": str(event.get("end_date") or ""),
            "url": str(event.get("url") or ""),
        }
        if location:
            item["location"] = location
        payload.append(item)
    return payload
