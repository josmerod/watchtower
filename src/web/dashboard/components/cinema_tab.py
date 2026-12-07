"""Cine tab: what is on at the cinemas of València and its area, by day.

The cinema ETL writes one record per screening; the tab reads them through a
repository, together with the status of the last run (which listing pages
answered and which did not). The layout is drawn from the files when the tab
is opened, and one callback redraws the list when the day or a filter changes.

The list of a day is one folded row per film (T-222). The row carries the
title, the start times in order and where the film is on; opening it gives
one line per cinema. Today it opens on the next three hours and a selector
shows the whole day; any other day is shown whole. The sessions that have
already started are dimmed and come last, so the first row is the film that
can still be seen soonest.

Over the list sits one line with the three selectors, the checkbox and the
counts. The callback draws it with the list: the two filters and the checkbox
with the value they were given, the window with the value that goes with the
day, the next three hours for today and the whole day for any other day. The
controls hold their value from one draw to the next, so a change of day is
told apart from a change of window, and today always opens on the next three
hours.

A checkbox keeps only the films released this week, Monday to Sunday in the
calendar of the cinemas; the week is the one of the day being looked at. The
release date is the one FilmAffinity publishes, which the ETL stores with each
session. A film no source dates, or one dated in another week, is not a
release of the week and never comes under the checkbox; a film that is one
says so on its row, whether the checkbox is ticked or not.

Until the first cycle after a deploy has written the files, the tab says so in
one muted line, and the repositories say it at INFO: a file that is not there
yet is the expected state of a fresh deploy, not a failure (T-222).
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash_bootstrap_components as dbc
from dash import Dash, Input, Output, callback_context, dcc, html

from src.exceptions.base import error_frames, error_text
from src.repositories import BaseRepository, RepositoryError
from src.utils.datetime_utils import in_utc, read_stamp
from src.utils.logging import get_logger
from src.web.dashboard.utils import DROPDOWN_LABELS, get_data_path

logger = get_logger(__name__)

SESSIONS_FILE = ("cinema", "cinema_sessions_latest.json")
STATUS_FILE = ("cinema", "cinema_sources_latest.json")

# The value of both filters that keeps every session, and how each of them reads.
ALL = "all"
ALL_CINEMAS = "Todos los cines"
ALL_VERSIONS = "Todas las versiones"
VERSION_ORDER = ("VOSE", "VOS", "VO", "DOB")
SOURCES = (("exhicine.es", "https://exhicine.es"), ("cinesbabel.com", "https://cinesbabel.com"), ("ivc.gva.es", "https://ivc.gva.es"), ("filmaffinity.com", "https://www.filmaffinity.com"))

# What a view shows of today: the sessions that start within the next three hours (``SOON``), or the
# whole day (``DAY``). Another day is always shown whole.
SOON = "soon"
DAY = "day"
SOON_HOURS = 3
WINDOW_OPTIONS = [{"label": "Próximas 3 horas", "value": SOON}, {"label": "Todo el día", "value": DAY}]
# The width of the window selector's longest label: it keeps it with the shorter one, so the line does not move.
WINDOW_MIN_WIDTH = "10.6rem"
# The start times a film's row prints; the rest are counted at the end of the row and wait in the fold.
ROW_CHIPS = 6
# The checkbox that keeps only the films released this week: what it is called, and the tag a row
# carries when its film is one of them.
RELEASES_LABEL = "Estrenos de la semana"
RELEASE_TAG = {
    "border": "1px solid var(--wt-accent)",
    "borderRadius": "999px",
    "color": "var(--wt-accent)",
    "backgroundColor": "rgba(196, 181, 253, 0.12)",
    "fontSize": "0.8rem",
    "lineHeight": "1.5",
    "padding": "0 8px",
    "whiteSpace": "nowrap",
}
# The prop a change of day arrives through; the selectors of the bar are redrawn with the list.
DAY_INPUT = "cinema-day.active_tab"

_MADRID = ZoneInfo("Europe/Madrid")
_WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
_WEEKDAYS_FULL = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
_MONTHS = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
_MONTHS_FULL = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
# A session whose time cannot be read: last in every order, and never "started".
_NEVER = datetime.max.replace(tzinfo=_MADRID)


# --- Data Loading ---


class CinemaFileRepository(BaseRepository[Any]):
    """A repository over one file of the cinema ETL, which the first cycle after a deploy has not written yet.

    ``BaseRepository.get`` raises for a file that is there and cannot be read, and says it at DEBUG: the line a reader
    sees is the one this tab writes when it catches the error (T-454). A file that is not there yet is the expected
    state of a fresh deploy, not a failure: it is said once at INFO and reads as no data. Nothing is cached for it, so
    the sessions show as soon as the first cycle writes them.
    """

    def get(self, force_refresh: bool = False) -> Any:
        """The data, or the empty data while the file is not written; a file that is there and cannot be read is an error."""
        if not force_refresh and self._is_cached():
            self._logger.debug(f"Cache hit for {self.data_path.name}")
            return self._cache.data  # type: ignore
        if not self.data_path.exists():
            self._logger.info(f"{self.data_path.name} is not written yet: the first cycle after a deploy writes it")
            self._cache = None
            return self.transform_data(None)
        return super().get(force_refresh=True)


class CinemaSessionsRepository(CinemaFileRepository):
    """Repository for the cinema sessions: one record per screening."""

    def __init__(self, data_path: Path | None = None):
        """Point at the sessions file unless another path is given (the tests give one under tmp)."""
        super().__init__(data_path=data_path if data_path is not None else Path(get_data_path(*SESSIONS_FILE)), cache_ttl_seconds=3600, enable_cache=True)

    def transform_data(self, raw_data: Any) -> list[dict[str, Any]]:
        """Keep the records that say what, where and when; a file that is not a list of them, or no file yet, gives nothing."""
        if not isinstance(raw_data, list):
            return []
        return [record for record in raw_data if isinstance(record, dict) and all(isinstance(record.get(field), str) and record[field] for field in ("title", "cinema", "date", "time"))]


class CinemaStatusRepository(CinemaFileRepository):
    """Repository for what the last run read: one line per listing page, with the reason when it failed."""

    def __init__(self, data_path: Path | None = None):
        """Point at the status file unless another path is given."""
        super().__init__(data_path=data_path if data_path is not None else Path(get_data_path(*STATUS_FILE)), cache_ttl_seconds=3600, enable_cache=True)

    def transform_data(self, raw_data: Any) -> dict[str, Any]:
        """The status as the ETL wrote it; anything else, or no file yet, gives an empty status."""
        return raw_data if isinstance(raw_data, dict) else {}


# Create singleton instances
sessions_repo = CinemaSessionsRepository()
status_repo = CinemaStatusRepository()


def load_sessions() -> list[dict[str, Any]]:
    """The sessions the last run saved, or nothing when the file is missing or unreadable."""
    try:
        return sessions_repo.get()
    except RepositoryError as exc:
        logger.warning("Cine: could not load the sessions: %s", error_text(exc))
        return []


def load_status() -> dict[str, Any]:
    """The status of the last run, or an empty status when the file is missing or unreadable."""
    try:
        return status_repo.get()
    except RepositoryError as exc:
        logger.warning("Cine: could not load the sources status: %s", error_text(exc))
        return {}


# --- The view of the sessions: pure functions, so the tab is tested without a browser ---


def cinema_now() -> datetime:
    """Now, in the calendar of the cinemas."""
    return datetime.now(_MADRID)


def _day(value: Any) -> date | None:
    """Read a day printed as YYYY-MM-DD, or None when it is not one."""
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _start(record: dict[str, Any], day: date) -> datetime:
    """When a session of ``day`` starts, in the calendar of the cinemas; ``_NEVER`` when its time is not a clock time."""
    try:
        return datetime.combine(day, time.fromisoformat(str(record.get("time"))), tzinfo=_MADRID)
    except ValueError:
        return _NEVER


def _is_today(day: date, reference: date) -> bool:
    """True when ``day`` is the reference day."""
    return day == reference


def _is_tomorrow(day: date, reference: date) -> bool:
    """True when ``day`` is the day after the reference day."""
    return (day - reference).days == 1


def _short_day(day: date) -> str:
    """A day as the bar and a week print it: "sáb 28 nov"."""
    return f"{_WEEKDAYS[day.weekday()]} {day.day} {_MONTHS[day.month - 1]}"


def _bar_label(day: date, reference: date, with_month: bool) -> str:
    """A day as the bar prints it: "Hoy · sáb 28 nov", "Mañana · dom 29 nov", then "lun 30" or "mar 1 dic"."""
    printed = _short_day(day) if with_month else f"{_WEEKDAYS[day.weekday()]} {day.day}"
    if _is_today(day, reference):
        return f"Hoy · {printed}"
    if _is_tomorrow(day, reference):
        return f"Mañana · {printed}"
    return printed


def day_heading(day: date, reference: date) -> str:
    """The selected day in full, over its list: "Hoy, sábado 28 de noviembre", "jueves 10 de diciembre"."""
    lead = "Hoy, " if _is_today(day, reference) else "Mañana, " if _is_tomorrow(day, reference) else ""
    return f"{lead}{_WEEKDAYS_FULL[day.weekday()]} {day.day} de {_MONTHS_FULL[day.month - 1]}"


def published_days(sessions: Iterable[dict[str, Any]], reference: date) -> list[dict[str, Any]]:
    """Every day with a session, from ``reference`` on, in order, each with its number of sessions.

    The bar scrolls sideways (the dashboard styles every tab list that way), so a month of days still
    takes one line. The month is printed on the first two days and whenever it changes: the rest read
    "mié 2", which fits more of them in view.

    Args:
        sessions: The session records of every day.
        reference: Today, in the calendar of the cinemas.

    Returns:
        One option per published day, the earliest first. Yesterday is left out even when the last run
        still lists it.
    """
    counts = Counter(record["date"] for record in sessions)
    days: list[dict[str, Any]] = []
    previous: date | None = None
    for value in sorted(counts):
        day = _day(value)
        if day is None or day < reference:
            continue
        with_month = previous is None or _is_tomorrow(day, reference) or day.month != previous.month
        days.append({"value": value, "label": _bar_label(day, reference, with_month), "count": counts[value]})
        previous = day
    return days


def cinema_options(sessions: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Every cinema, in the order the sessions list it (the ETL lists Cine Tívoli first), after "Todos los cines"."""
    cities: dict[str, str] = {}
    for record in sessions:
        cities.setdefault(record["cinema"], str(record.get("city") or ""))
    return [{"label": ALL_CINEMAS, "value": ALL}, *({"label": f"{cinema} · {city}" if city else cinema, "value": cinema} for cinema, city in cities.items())]


def version_options(sessions: Iterable[dict[str, Any]]) -> list[dict[str, str]]:
    """Each version the sessions carry, in reading order with its number of sessions, after "Todas las versiones"."""
    counts = Counter(str(record.get("version") or "") for record in sessions)
    return [{"label": ALL_VERSIONS, "value": ALL}, *({"label": f"{version} · {counts[version]}", "value": version} for version in VERSION_ORDER if counts.get(version))]


def select_sessions(sessions: Iterable[dict[str, Any]], day: str, cinema: str = ALL, version: str = ALL) -> list[dict[str, Any]]:
    """The sessions of one day that pass both filters, in the order they are listed.

    Args:
        sessions: The session records of every day.
        day: The selected day as YYYY-MM-DD.
        cinema: A cinema name, or ``ALL``.
        version: A version label, or ``ALL``.

    Returns:
        The matching records; nothing when the day is not one of the published days.
    """
    return [record for record in sessions if record["date"] == day and cinema in (ALL, record["cinema"]) and version in (ALL, record.get("version") or "")]


def _count(number: int, singular: str, plural: str | None = None) -> str:
    """Count with the right word: "1 película", "12 películas"."""
    return f"{number} {singular if number == 1 else plural or singular + 's'}"


def counts_line(sessions: list[dict[str, Any]]) -> str:
    """How many films, sessions and cinemas the selection holds."""
    films = {record["title"].casefold() for record in sessions}
    cinemas = {record["cinema"] for record in sessions}
    return f"{_count(len(films), 'película')} · {_count(len(sessions), 'sesión', 'sesiones')} · {_count(len(cinemas), 'cine')}"


def window_of(day: str, now: datetime, asked: str | None, day_changed: bool = False) -> str:
    """The window a view shows: for today the one asked for, the whole day for any other day.

    The selectors are drawn with the list and hold their value from one draw to the next, so the window that
    reaches the callback with a new day is the one the previous day showed (the whole day, for it was not
    today). A change of day ignores it and starts today on the next three hours.

    Args:
        day: The selected day as YYYY-MM-DD.
        now: Now, in the calendar of the cinemas.
        asked: The window the selector holds: ``SOON`` or ``DAY``.
        day_changed: Whether the day, and nothing else, set the callback off.
    """
    chosen = _day(day)
    if chosen is None or not _is_today(chosen, now.date()):
        return DAY
    return SOON if day_changed or asked == SOON else DAY


def day_changed(triggered: Iterable[str]) -> bool:
    """Whether the day, and nothing else, is what set the callback off, from the prop ids that changed ("id.prop")."""
    changed = [prop for prop in triggered if prop and prop != "."]
    return bool(changed) and all(prop == DAY_INPUT for prop in changed)


def select_window(sessions: list[dict[str, Any]], day: date, now: datetime, window: str = SOON) -> list[dict[str, Any]]:
    """Of one day's sessions, the ones the window shows.

    Args:
        sessions: The sessions of one day.
        day: That day.
        now: Now, in the calendar of the cinemas.
        window: ``SOON`` keeps the sessions that start within the next ``SOON_HOURS`` hours, those that
            have already started included in neither; ``DAY`` keeps them all.

    Returns:
        The sessions of the window, in the order they came.
    """
    if window != SOON:
        return list(sessions)
    end = now + timedelta(hours=SOON_HOURS)
    return [record for record in sessions if now <= _start(record, day) < end]


def window_label(now: datetime) -> str:
    """The three hours the window covers, "18:40 a 21:40"."""
    return f"{now:%H:%M} a {now + timedelta(hours=SOON_HOURS):%H:%M}"


def week_of(day: date) -> tuple[date, date]:
    """The week ``day`` belongs to as the tab counts releases: Monday to Sunday."""
    monday = day - timedelta(days=day.weekday())
    return monday, monday + timedelta(days=6)


def week_label(week: tuple[date, date]) -> str:
    """A week as the tab prints it: "lun 30 nov a dom 6 dic"."""
    return f"{_short_day(week[0])} a {_short_day(week[1])}"


def releases_of_week(sessions: Iterable[dict[str, Any]], week: tuple[date, date]) -> dict[str, date]:
    """The films released in ``week``, by the key the tab groups them under, with the day each was released.

    A film is a release of the week when a source publishes a release date for it and every date
    published for it falls in the week. A film without a date, or with dates in and out of the week, is
    not one: new in a listing is not just released, and a date is never guessed from the sessions.

    Args:
        sessions: The session records of every day: a film is dated by all the sessions under its title.
        week: The Monday and the Sunday of the week.
    """
    dates: dict[str, set[date]] = {}
    for record in sessions:
        released = _day(record.get("release_date"))
        if released is not None:
            dates.setdefault(record["title"].casefold(), set()).add(released)
    start, end = week
    return {key: min(days) for key, days in dates.items() if all(start <= released <= end for released in days)}


@dataclass
class Film:
    """One film of a selection: the sessions its row and its fold print, when it can next be seen, and its release day when it is one of the week."""

    title: str
    records: list[dict[str, Any]]
    cinemas: list[tuple[str, list[dict[str, Any]]]]
    next_start: datetime | None
    release: date | None = None


def group_by_film(sessions: list[dict[str, Any]], day: date, now: datetime, releases: dict[str, date] | None = None) -> list[Film]:
    """The sessions of one day by film, whatever case each listing spells the title in: one folded row each.

    Films go by the next start that has not passed, so the first row is the film that can still be seen
    soonest; a film whose sessions have all started, or whose times cannot be read, comes last, by title.
    A film's sessions go by time, the ones that have started last, which is the order its row prints them
    in. Its fold lists each cinema's sessions by time alone, and the cinemas by the next time each shows
    the film, a cinema with nothing left to start last; ties go in the order of the list (Cine Tívoli
    first). The title of the film is the spelling most of its sessions use, ties in the order of the list.

    Args:
        sessions: The sessions of one day, already filtered.
        day: That day.
        now: Now, in the calendar of the cinemas.
        releases: What ``releases_of_week`` gives: each film of the week with its release day.

    Returns:
        One ``Film`` per film, in the order the list prints them.
    """

    def next_of(starts: Iterable[datetime]) -> datetime | None:
        """The earliest of ``starts`` that has not passed; None when they all have or none is a clock time."""
        return min((start for start in starts if start != _NEVER and start >= now), default=None)

    cinema_order: dict[str, int] = {}
    timed: list[tuple[datetime, dict[str, Any]]] = []
    for record in sessions:
        cinema_order.setdefault(record["cinema"], len(cinema_order))
        timed.append((_start(record, day), record))
    timed.sort(key=lambda item: (item[0] < now, item[0], cinema_order[item[1]["cinema"]], item[1].get("version") or ""))

    films: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
    for item in timed:
        films.setdefault(item[1]["title"].casefold(), []).append(item)

    groups: list[Film] = []
    for key, items in films.items():
        lines: dict[str, list[tuple[datetime, dict[str, Any]]]] = {}
        for start, record in items:
            lines.setdefault(record["cinema"], []).append((start, record))
        cinemas: list[tuple[datetime | None, int, str, list[dict[str, Any]]]] = []
        for cinema, shown in lines.items():
            shown.sort(key=lambda item: (item[0], item[1].get("version") or "", item[1].get("format") or ""))
            cinemas.append((next_of(start for start, _ in shown), cinema_order[cinema], cinema, [record for _, record in shown]))
        cinemas.sort(key=lambda line: (line[0] is None, line[0] or _NEVER, line[1]))
        title = Counter(record["title"] for record in sessions if record["title"].casefold() == key).most_common(1)[0][0]
        groups.append(
            Film(
                title=title,
                records=[record for _, record in items],
                cinemas=[(cinema, shown) for _, _, cinema, shown in cinemas],
                next_start=next_of(start for start, _ in items),
                release=(releases or {}).get(key),
            )
        )
    groups.sort(key=lambda film: (film.next_start or _NEVER, film.title.casefold()))
    return groups


def showtimes(film: Film) -> list[tuple[str, list[dict[str, Any]]]]:
    """A film's sessions as the start times its row prints, in order.

    One per start time, version and format: two cinemas that show a film at 19:20 share a time on the
    row, and each keeps its own chip in the fold. The sessions are in the order the film lists them.
    """
    times: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for record in film.records:
        times.setdefault((record["time"], record.get("version") or "", record.get("format") or ""), []).append(record)
    return [(_chip_label(records[0]), records) for records in times.values()]


# --- Layout ---


def _heading() -> list[Any]:
    """The title of the tab on one line, with what it shows; the same with and without sessions."""
    return [html.H3(["🎬 Cine", html.Span("Qué se proyecta en los cines de València y su área.", className="text-muted ms-2", style={"fontSize": "0.9rem", "fontWeight": 400})], className="mb-2")]


def _chip_label(record: dict[str, Any]) -> str:
    """What a session's chip prints: "19:20 · VOSE", "15:00 · IMAX", "22:30"."""
    return " · ".join(part for part in (record["time"], record.get("version") or "", record.get("format") or "") if part)


def _facts(record: dict[str, Any]) -> str:
    """What the listing says about a film: "2026 · 152 min · Denis Villeneuve"; "" when it says nothing."""
    minutes = record.get("duration_min")
    return " · ".join(str(part) for part in (record.get("year"), f"{minutes} min" if minutes else None, record.get("director") or None) if part)


def _about(film: Film) -> Any:
    """The last line of a film's fold: what the listing says about the film, then a link to its page; nothing when it gives neither."""
    record = film.records[0]
    facts = _facts(record)
    film_url = str(record.get("film_url") or "")
    if not facts and not film_url:
        return None
    parts: list[Any] = [html.Span(facts, className="small text-muted")] if facts else []
    if film_url:
        parts.append(html.A("Ficha de la película", href=film_url, target="_blank", rel="noopener noreferrer", className="small"))
    return html.Span(parts, className="d-inline-flex flex-wrap align-items-center gap-2")


def _chip(label: str, ticket_url: str, tip: str, started: bool) -> dbc.Button:
    """A start time that opens the ticket page, in a new tab so the list stays where it is.

    A session that has already started keeps its chip, dimmed: the cinema's page is still where it leads.
    """
    button = dbc.Button(label, href=ticket_url or None, disabled=not ticket_url, color="outline-primary", size="sm", className="cinema-session-chip me-1 mb-1", title=tip or None)
    if ticket_url:
        button.target, button.rel = "_blank", "noopener noreferrer"  # dbc 2.0 no longer opens an external_link button in one
    if started:
        button.style = {"opacity": "0.45"}
    return button


def _session_chip(record: dict[str, Any], day: date, now: datetime) -> dbc.Button:
    """The chip of one session, in the fold: its tooltip names the cinema, the room and the audio."""
    return _chip(
        _chip_label(record), str(record.get("ticket_url") or ""), " · ".join(part for part in (record["cinema"], record.get("room") or "", record.get("language") or "") if part), _start(record, day) < now
    )


def _showtime_chip(records: list[dict[str, Any]], day: date, now: datetime) -> dbc.Button:
    """The chip of one start time, on the row: it leads to the first cinema that shows it and names them all."""
    cinemas = list(dict.fromkeys(record["cinema"] for record in records))
    return _chip(_chip_label(records[0]), str(records[0].get("ticket_url") or ""), " · ".join(cinemas), _start(records[0], day) < now)


def _release_tag(released: date) -> html.Span:
    """What a row says of a film released this week: a small tag with the day, "Estreno · vie 27 nov"."""
    return html.Span(f"Estreno · {_short_day(released)}", className="cinema-release me-1 mb-1", style=RELEASE_TAG, title="Se estrena esta semana: fecha de estreno que publica FilmAffinity")


def film_row(film: Film, day: date, now: datetime, first: bool = False) -> html.Details:
    """One film, folded: its row has the title, its next start times and where it is on; its fold has one line per cinema.

    The row is the native summary of a ``details`` element: it opens without Bootstrap's scripts, which
    the dashboard does not load. Two things keep the browser's disclosure triangle on the row's line:
    the row is an inline-level box (a block one leaves the triangle on a line of its own), and it is
    1.2 em narrower than the summary, the room the triangle takes on that line. The row's top is set on
    that line's top and its padding is what centres the title on the triangle. The title is plain text,
    so a click anywhere on the row but its chips opens the fold; the film's page is a link in the fold.
    A long title is cut with an ellipsis, so the tooltip gives it whole and then what the listing says of
    the film. A film released this week carries a tag in front of its start times, whether the checkbox is
    ticked or not.

    On a phone the title takes the first line and the start times the next ones, with "where" at their
    end; from 768 px on they share a line, "where" at its right end. The start times ask for all the room
    their chips need: a line that already holds the title has no room for that much, so there they go
    under it and shrink to the line, and a line with room left grows to put "where" at its end.
    """
    times = showtimes(film)
    shown, rest = times[:ROW_CHIPS], times[ROW_CHIPS:]
    where = film.cinemas[0][0] if len(film.cinemas) == 1 else f"en {_count(len(film.cinemas), 'cine')}"
    row = html.Div(
        [
            html.Span(
                film.title,
                className="cinema-name cinema-film-title fw-bold",
                title=" · ".join(part for part in (film.title, _facts(film.records[0])) if part),
                style={"minWidth": 0, "overflow": "hidden", "textOverflow": "ellipsis", "whiteSpace": "nowrap"},
            ),
            html.Div(
                ([_release_tag(film.release)] if film.release else [])
                + [_showtime_chip(records, day, now) for _, records in shown]
                + ([html.Span(f"+{len(rest)}", className="text-muted small ms-1", title=f"Otros {len(rest)} horarios: despliega la película")] if rest else [])
                + [html.Span(where, className="text-muted small", style={"marginLeft": "auto", "whiteSpace": "nowrap", "paddingLeft": "0.5rem"})],
                className="cinema-sessions d-flex flex-wrap align-items-center",
                style={"flex": "1 1 max-content"},
            ),
        ],
        className="d-inline-flex flex-wrap align-items-center",
        style={"width": "calc(100% - 1.2em)", "verticalAlign": "top", "gap": "0 8px", "padding": "2px 0"},
    )
    # The fold: one line per cinema, its name in front of its start times, then what the listing says about
    # the film with its page. Not a Bootstrap row: the legacy sheets give every .row a 24 px bottom margin.
    # The rules that keep the names in a column and the chips small are in zz_visual_refresh.css, under
    # .cinema-card. An empty name keeps the facts under the start times, where their column starts.
    lines: list[Any] = [
        html.Div(
            [html.Span(cinema, className="fw-semibold small text-muted cinema-name"), *[_session_chip(record, day, now) for record in cinema_records]],
            className="cinema-sessions d-flex flex-wrap align-items-center",
        )
        for cinema, cinema_records in film.cinemas
    ]
    about = _about(film)
    if about is not None:
        lines.append(html.Div([html.Span(className="cinema-name"), about], className="cinema-sessions d-flex flex-wrap align-items-center"))
    # The fold starts under the title, which stands after the triangle's room.
    return html.Details(
        [html.Summary(row, style={"paddingLeft": "1.4em"}), html.Div(lines, style={"padding": "0 0 6px 1.4em"})],
        className="cinema-film",
        open=False,
        style=None if first else {"borderTop": "1px solid var(--wt-border)"},
    )


def film_list(films: list[Film], day: date, now: datetime) -> html.Div:
    """The folded rows of a day, in one bordered list.

    Not a Bootstrap card: the legacy sheets lift a card under the pointer, and give an off-screen one a
    720 px placeholder height until it is scrolled to. A plain box has neither.
    """
    return html.Div(
        [film_row(film, day, now, first=index == 0) for index, film in enumerate(films)],
        className="cinema-card",
        style={"border": "1px solid var(--wt-border)", "borderRadius": "var(--wt-radius)", "padding": "0 12px"},
    )


def _bar(sessions: list[dict[str, Any]], cinema: str, version: str, window: str, today: bool, releases: bool, notes: list[str]) -> html.Div:
    """One line over the list: the three selectors and the checkbox, then the day in full with what the list holds.

    The controls are drawn by the callback that draws the list: the two filters and the checkbox with the
    value they were given, the window with the value that goes with the day. On a phone the bar is a grid
    of single lines, so each control takes one, wide enough for its label, and the counts go under them;
    from 768 px on it is a line, the checkbox next to the window. The window keeps one width whichever of
    its two labels it shows, so nothing in the line moves when it changes.
    """
    selectors = (
        dcc.Dropdown(id="cinema-cinema-filter", options=cinema_options(sessions), value=cinema, clearable=False, labels=DROPDOWN_LABELS),
        dcc.Dropdown(id="cinema-version-filter", options=version_options(sessions), value=version, clearable=False, labels=DROPDOWN_LABELS),
    )
    window_selector = (
        dcc.Dropdown(id="cinema-window", options=WINDOW_OPTIONS, value=window, clearable=False, disabled=not today, className="flex-grow-1", style={"minWidth": WINDOW_MIN_WIDTH}, labels=DROPDOWN_LABELS),
        dbc.Checkbox(id="cinema-releases", label=RELEASES_LABEL, value=releases, className="mb-0", labelClassName="text-muted"),
    )
    return html.Div(
        [html.Div(selector, className="flex-md-grow-1", style={"flex": "0 1 auto", "minWidth": "9rem"}) for selector in selectors]
        + [html.Div(window_selector, className="d-grid d-md-flex flex-wrap align-items-center gap-2", style={"flex": "0 1 auto", "minWidth": "9rem"})]
        + [html.Div([html.P(note, className="text-muted small mb-0") for note in notes], style={"flex": "6 1 16rem", "minWidth": "14rem"})],
        className="d-grid d-md-flex flex-wrap align-items-center gap-2 mb-2",
    )


def _no_match() -> dbc.Alert:
    """What the list says when not one session of the day passes the filters."""
    return dbc.Alert(["No hay sesiones que coincidan con este día y estos filtros.", html.Br(), html.Small('Prueba con otro día, otro cine o "Todos" en los filtros.')], color="info", className="my-2")


def _no_releases(day_sessions: list[dict[str, Any]]) -> html.Div:
    """What the list says when the checkbox is ticked and no film of the list is a release of the week.

    Args:
        day_sessions: The sessions of the day that pass the filters, with the checkbox left out: what
            unticking it shows.
    """
    everything = f"desmarca «Estrenos de la semana» para verlas: {counts_line(day_sessions)}."
    if not any(_day(record.get("release_date")) for record in day_sessions):
        lead = "Ninguna fuente publica la fecha de estreno de las películas de esta lista."
        hint = f"Sin fecha de estreno no hay estreno que mostrar · {everything}"
    else:
        lead = "Ninguna película de esta lista se estrena esta semana."
        hint = f"Casi todos los estrenos llegan el viernes · {everything}"
    return html.Div([html.P(lead, className="mb-1"), html.P(hint, className="text-muted small mb-0")], className="my-3")


def _nothing_soon(selected: list[dict[str, Any]], day: date, now: datetime) -> html.Div:
    """What the list says when nothing starts in the window: how to see the rest of the day, in so many words."""
    upcoming = [start for record in selected if (start := _start(record, day)) >= now]
    if upcoming:
        lead = f"Nada empieza en las próximas {SOON_HOURS} horas ({window_label(now)})."
        hint = f"La próxima sesión empieza a las {min(upcoming):%H:%M} · «Todo el día» muestra {counts_line(selected)}."
    else:
        lead = "Hoy ya no queda ninguna sesión por empezar."
        hint = f"«Todo el día» muestra las que han pasado: {counts_line(selected)}."
    return html.Div([html.P(lead, className="mb-1"), html.P(hint, className="text-muted small mb-0")], className="my-3")


def results_view(sessions: list[dict[str, Any]], day: str, now: datetime, cinema: str = ALL, version: str = ALL, window: str = SOON, releases: bool = False, day_changed: bool = False) -> html.Div:
    """The list for one day: a line of controls with the counts, then one folded row per film.

    Args:
        sessions: The session records of every day.
        day: The selected day as YYYY-MM-DD.
        now: Now, in the calendar of the cinemas.
        cinema: A cinema name, or ``ALL``.
        version: A version label, or ``ALL``.
        window: ``SOON`` or ``DAY``; kept only for today, see ``window_of``.
        releases: Whether only the films released this week are listed; see ``releases_of_week``. The week
            is the one the selected day belongs to.
        day_changed: Whether the day, and nothing else, is what set the callback off.
    """
    day_sessions = select_sessions(sessions, day, cinema, version)
    chosen = _day(day)
    window = window_of(day, now, window, day_changed)
    today = chosen is not None and _is_today(chosen, now.date())
    if chosen is None or not day_sessions:
        return html.Div([_bar(sessions, cinema, version, window, today, releases, [day_heading(chosen, now.date()) if chosen else day]), _no_match()])
    week = week_of(chosen)
    dated = releases_of_week(sessions, week)
    selected = [record for record in day_sessions if record["title"].casefold() in dated] if releases else day_sessions
    shown = select_window(selected, chosen, now, window)
    notes = [f"{day_heading(chosen, now.date())}{f' · {counts_line(shown)}' if shown else ''}"]
    if releases:
        notes.append(f"Estrenos de la semana: del {week_label(week)}")
    if window == SOON and len(shown) != len(selected):
        films = len({record["title"].casefold() for record in selected})
        notes.append(f"De {window_label(now)} · en todo el día: {_count(films, 'película')} y {_count(len(selected), 'sesión', 'sesiones')}")
    if releases and not selected:
        body: Any = _no_releases(day_sessions)
    elif not shown:
        body = _nothing_soon(selected, chosen, now)
    else:
        body = film_list(group_by_film(shown, chosen, now, dated), chosen, now)
    return html.Div([_bar(sessions, cinema, version, window, today, releases, notes), body])


def _empty_state(written: bool) -> html.P:
    """What the tab says with no session to list, quietly.

    Args:
        written: Whether the sessions file is there. Until the first cycle writes it, what the user sees
            is a deploy still warming up, not a fault, so it is one muted line and nothing more.
    """
    if not written:
        return html.P("Aún sin datos: el primer ciclo tarda unos minutos.", className="text-muted small mt-3 mb-0")
    return html.P("No hay sesiones publicadas a partir de hoy.", className="text-muted small mt-3 mb-0")


def unread_note(status: dict[str, Any]) -> dbc.Alert | None:
    """The warning for the listings the last run could not read; nothing when every one answered."""
    failed = [entry for entry in status.get("listings", []) if isinstance(entry, dict) and entry.get("error")]
    if not failed:
        return None
    names = ", ".join(str(entry.get("cinema") or entry.get("url") or "un cine") for entry in failed)
    return dbc.Alert([html.Strong("Sin actualizar en la última lectura: "), names, html.Br(), html.Small("Sus sesiones pueden faltar o ser de un día anterior.")], color="warning", className="py-2 small mt-3")


def _updated_line(status: dict[str, Any]) -> str:
    """When the last run wrote the sessions, in the hour of the cinemas; "" when the status does not say.

    A stamp without its zone is UTC, like the one the run writes with it (T-409): ``read_stamp()`` answers the instant
    whichever way the status file says it (T-428), and the line keeps the clock of Madrid.
    """
    try:
        moment = in_utc(read_stamp(status.get("generated_at") or "")).astimezone(_MADRID)
    except ValueError:
        return ""
    return f"Actualizado: {moment.day} {_MONTHS[moment.month - 1]} {moment.year} · {moment.strftime('%H:%M')}"


def footer(status: dict[str, Any]) -> html.P:
    """Where the sessions come from, and when they were read."""
    parts: list[Any] = ["Fuentes: "]
    for index, (name, url) in enumerate(SOURCES):
        parts.append(html.A(name, href=url, target="_blank", rel="noopener noreferrer", className="text-decoration-none"))
        if index < len(SOURCES) - 1:
            parts.append(", ")
    updated = _updated_line(status)
    if updated:
        parts.append(f" · {updated}")
    return html.P(parts, className="text-muted small mt-3 mb-0")


def render_cinema_tab() -> dbc.Container:
    """Return the full default view (today, the next three hours); called every time the tab is selected."""
    sessions = load_sessions()
    status = load_status()
    now = cinema_now()
    days = published_days(sessions, now.date())
    if not days:
        return dbc.Container([*_heading(), html.Div(_empty_state(sessions_repo.is_available()), id="cinema-results")], fluid=True)

    return dbc.Container(
        [
            *_heading(),
            dbc.Tabs([dbc.Tab(label=option["label"], tab_id=option["value"]) for option in days], id="cinema-day", active_tab=days[0]["value"]),
            html.Div(results_view(sessions, days[0]["value"], now), id="cinema-results"),
            unread_note(status),
            footer(status),
        ],
        fluid=True,
    )


# --- Callbacks for Interactivity ---


def register_cinema_callbacks(app: Dash) -> None:
    """Register the Cine tab's callbacks: one callback per output component."""

    @app.callback(
        Output("cinema-results", "children"),
        Input("cinema-day", "active_tab"),
        Input("cinema-cinema-filter", "value"),
        Input("cinema-version-filter", "value"),
        Input("cinema-window", "value"),
        Input("cinema-releases", "value"),
        prevent_initial_call=True,
    )
    def update_results(day: str | None, cinema: str | None, version: str | None, window: str | None, releases: bool | None) -> Any:
        """Redraw the list for the selected day, the filters, the checkbox and the window; a change of day starts from the day's own window."""
        try:
            return results_view(load_sessions(), day or "", cinema_now(), cinema or ALL, version or ALL, window or SOON, bool(releases), day_changed=day_changed(callback_context.triggered_prop_ids))
        except Exception as exc:  # show the failure in the tab instead of breaking the app
            logger.error(f"Cine: could not update the list: {error_text(exc)}\n{error_frames(exc)}")
            return dbc.Alert(f"No se pudo actualizar la lista: {error_text(exc)}", color="danger")
