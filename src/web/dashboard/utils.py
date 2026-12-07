"""Shared utilities for the Dashboard."""

import os
from datetime import UTC, datetime
from typing import Any

import dash
import pandas as pd
from dash import dcc

from src.utils.datetime_utils import first_of_year_or_month, in_utc, read_stamp
from src.utils.file_system import find_project_root
from src.utils.logging import get_logger

logger = get_logger(__name__)

# What every graph states in its layout, as ``**DARK_FIGURE``. Plotly draws a figure for a white page unless told
# otherwise, and the dashboard then shows dark text on a dark paper. The template brings the light text, the
# axis lines and the legend colors; the two backgrounds stay transparent so the card shows through.
DARK_FIGURE = {"template": "plotly_dark", "paper_bgcolor": "rgba(0, 0, 0, 0)", "plot_bgcolor": "rgba(0, 0, 0, 0)"}
# What the dropdowns say inside the list they open: the search box, the buttons that clear, the empty result.
# Dash's own words are English, and it takes the whole set or none. Born in Videos, shared by every dropdown since
# T-316: the menu of a dcc.Dropdown is capped by the component itself (200 px, or the window less 100) and scrolls.
DROPDOWN_LABELS: dcc.Dropdown.Labels = {
    "select_all": "Seleccionar todo",
    "deselect_all": "Deseleccionar todo",
    "selected_count": "{num_selected} seleccionados",
    "search": "Buscar",
    "clear_search": "Borrar la búsqueda",
    "clear_selection": "Quitar la selección",
    "no_options_found": "Sin resultados",
}


def get_project_root():
    """The project root, the one every other module resolves too (``find_project_root``)."""
    return str(find_project_root())


def get_data_path(*path_parts):
    """Get a path within the data directory.

    Args:
        *path_parts: Path components to join (e.g., 'youtube', 'channel_name')

    Returns:
        str: Absolute path to the data file/directory
    """
    return os.path.join(get_project_root(), "data", *path_parts)


def get_config_path(*path_parts):
    """Get a path within the config directory, for a file that ships with the code.

    A deploy never writes the data volume, and in the container that volume hides ``/app/data`` of the image: a
    tracked file under ``data/`` never reaches production that way (T-337). A file every installation reads the
    same, like the catalog of the shortcuts, lives under ``config/`` and ships with the image.

    Args:
        *path_parts: Path components to join (e.g., 'predefined_shortcuts.json')

    Returns:
        str: Absolute path to the config file
    """
    return os.path.join(get_project_root(), "config", *path_parts)


def file_exists(filepath):
    """Check if a file exists and is a file (not a directory)."""
    return os.path.isfile(filepath)


# The names of the months of the page, abbreviated («6 dic 2026 04:30») and in full («miércoles 6 de enero»). The
# page speaks Spanish, and the locale of the process has no say in it: ``%b`` of ``strftime`` answers in that locale,
# and the header of Digest said «Semana del 29 Nov … al 06 Dec …» inside a sentence in Spanish. Ten tabs had each
# stopped that with a table of its own, all the same twelve (T-467); they read these two now. The abbreviated names:
# Benchmarks (``_fmt_day``), Cinema (``_short_day``, ``_updated_line``), Digest (``_fmt_dt``), Metrics (``_MONTHS``),
# Notifications (``_format_created``), Price Watch (``short_day``), Saved items (``saved_when``), Security
# (``_format_cve_date``) and Tech Radar (``_week_label``). The full names: Cinema (``day_heading``) and Valencia
# (``_MONTHS``). ``Tests/web/dashboard/test_one_table_of_months.py`` fails on a copy of the twelve elsewhere.
MONTHS_ES: tuple[str, ...] = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
MONTHS_FULL_ES: tuple[str, ...] = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")


def parse_date_universal(date_str, component_name="Unknown"):
    """Universal date parsing function for all dashboard components.

    Args:
        date_str: Date string to parse
        component_name: Name of the component calling this (for logging)

    Returns:
        datetime: Parsed datetime object in UTC, or None if parsing fails
    """
    if pd.isna(date_str) or not date_str or str(date_str).strip() in ("", "N/A", "null", "None", "undefined"):
        return None

    date_str = str(date_str).strip()

    # A date that names a year and no day: "2026-11" is the instant the month began and "2026" the first of January, the oldest the
    # record can be. Until T-398 no month was read (the record sorted last and showed «Sin fecha») and a year alone fell to the
    # timestamps below: 2026 seconds into 1970. The freshness watcher reads a month the same way, through the same function.
    year, _, month = date_str.partition("-")
    if len(year) == 4 and year.isdigit() and (not month or (len(month) == 2 and month.isdigit())):
        return first_of_year_or_month(date_str)  # "2026-13", "0000": there is no such month, no year zero

    # Try ISO format first
    try:
        # read_stamp() answers the instant in UTC whatever way the file says it (T-409): a date without a zone is UTC, as the
        # freshness watcher reads it (T-215), and astimezone() alone would take it as the local time of this process, a bare
        # date becoming the evening before. The dashboard keeps an aware clock: in_utc() names the zone of the answer.
        return in_utc(read_stamp(date_str))
    except ValueError:
        pass

    # Extended list of common formats including problematic ones from logs
    common_formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y-%b-%d",
        "%b %d, %Y",
        "%B %d, %Y",
        "%a, %d %b %Y %H:%M:%S %Z",
        "%a, %d %b %Y %H:%M:%S %z",
        "%d %b %Y %H:%M:%S %Z",
        "%d %b %Y %H:%M:%S %z",
        "%d %B %Y %H:%M:%S %Z",
        "%d %B %Y %H:%M:%S %z",
        "%m.%d.%y",
        # Day first for a date with slashes and four digits (T-457): the events of València write it so. The American format
        # stays after it, so a date only it reads still reads; the formats on two digits came from "6.14.25" and stay.
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%m/%d/%y",  # Handle formats like "6.14.25"
        "%Y-%m-%d %H:%M:%S.%f",
        "%Y-%m-%dT%H:%M:%S.%fZ",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%f",
        "%m-%d-%Y",
        # AWS/RSS formats
        "%a, %d %b %Y %H:%M:%S %z",
        "%a, %d %b %Y %H:%M:%S +0000",
        # Additional formats found in logs
        "%d %b %Y %H:%M:%S +0000",
        "%d %b %Y",
        "%Y/%m/%d",
        "%m-%d-%y",
        # PubMed-style dates (e.g. "2026-May-21", "2026-05-21")
        "%Y-%b-%d",
    ]

    for fmt in common_formats:
        try:
            dt = datetime.strptime(date_str, fmt)
            return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            continue

    # Try timestamp conversion
    try:
        ts = float(date_str)
        if ts > 10000000000:
            ts /= 1000  # Convert milliseconds to seconds
        return datetime.fromtimestamp(ts, tz=UTC)
    except ValueError:
        pass

    # Only show debug message for non-trivial date strings to reduce noise
    if len(date_str) > 3 and date_str not in ("N/A", "null", "None", "undefined"):
        logger.debug(f"Debug ({component_name}): Could not parse date: '{date_str[:50]}{'...' if len(date_str) > 50 else ''}'")
    return None


# The words that stand for nothing in a cell: the filler of the loaders of the cloud catalogs, and what a missing value reads like.
_NOTHING = frozenset({"n/a", "nan", "null", "none", "undefined"})


def filled(value: Any) -> Any:
    """The value when it says something: not missing, not blank, not an empty list and not a word that stands for nothing; else ``None``."""
    if isinstance(value, (list, tuple, dict)):
        return value if value else None
    if value is None or pd.isna(value):
        return None
    text = str(value).strip()
    return value if text and text.lower() not in _NOTHING else None


def cell(row: dict, key: str) -> Any:
    """What a cell of a table shows: the value when it says something, "N/A" when the key is missing or its value is empty (T-444, T-473).

    ``row.get(key, "N/A")`` fills a missing key alone: a value the catalog left empty went to the cell as it came, and the
    cell stayed empty. Born in the Learning tab for its Coursera cells (T-444); every table of Learning reads it since
    T-473, and the four of Games (bundles, deals, giveaways and trending). Each table reads the link of a title apart.
    """
    value = filled(row.get(key))
    return value if value is not None else "N/A"


def _is_click(entry: dict) -> bool:
    prop_id = str(entry.get("prop_id", ""))
    value = entry.get("value")
    return prop_id.endswith(".n_clicks") and isinstance(value, int) and not isinstance(value, bool) and value >= 1


def clicked_prop() -> str | None:
    """The ``id.prop`` of the click that set the running callback going, ``None`` when no button was clicked.

    With an ALL input the argument is the list of every button on screen and cannot tell which one changed; the
    click is in ``dash.ctx.triggered``, whose entries carry ``prop_id`` and ``value`` and nothing else. The id that
    clicked is ``dash.ctx.triggered_prop_ids[prop]`` (a dict for pattern ids).
    """
    return next((entry["prop_id"] for entry in dash.ctx.triggered if _is_click(entry)), None)


def only_inserted() -> bool:
    """Whether this call is Dash showing the callback its freshly inserted buttons, none of them clicked.

    A pattern-matching callback runs again, ``prevent_initial_call=True`` or not, when another callback inserts
    its buttons: ``dash.ctx.triggered`` lists each one with ``value=None``. That is not an action, and nothing
    should change on it. Any other prop in the list, or a click, makes it one.
    """
    changed = dash.ctx.triggered
    return not changed or all(entry.get("value") is None and str(entry.get("prop_id", "")).endswith(".n_clicks") for entry in changed)
