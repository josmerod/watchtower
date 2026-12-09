"""Saved-items persistence for the dashboard (spec 03 F3, read-it-later).

Items are stored in ``data/garden/saved_items.json`` keyed by a stable hash of
their URL/title so any tab (Knowledge Garden, News "🔎 Global", Tech Radar
"🔄 Todos" feed, Markets) can star an item and the "⭐ Guardados" views all
read the same file. Records carry a ``tab`` field with the originating tab so
the unified saved list stays coherent across sources.
"""

import contextlib
import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
from dash import Input, Output

from src.constants.months import MONTHS_ES
from src.exceptions.base import error_frames, error_text
from src.exceptions.etl import ETLError
from src.utils.datetime_utils import utc_now, utc_stamp
from src.utils.file_system import replace_file
from src.utils.logging import get_logger
from src.web.dashboard.utils import get_data_path

SAVED_FILE = Path(get_data_path("garden", "saved_items.json"))

logger = get_logger(__name__)

_lock = threading.Lock()
_MADRID = ZoneInfo("Europe/Madrid")

# hash -> full item dict, filled at render time by every tab that renders a
# star button, so a toggle callback can create a complete saved record on the
# first star (the button id only carries the hash). Shared across tabs: the
# hash is global, so the same item starred from two tabs is one record.
SAVE_CANDIDATES: dict[str, dict[str, Any]] = {}

# Snapshot of the saved file, kept while the file does not change. Every star
# button calls is_saved(), so a table render used to read and parse the whole
# file once per row (514 times for one Knowledge Garden render, T-136). The
# stamp is the file's (path, mtime, size) plus a counter of the writes made
# through toggle_saved(): two of them can land on the same mtime tick with the
# same length, which stat() alone could not tell apart.
_saved_cache: list[dict[str, Any]] = []
_saved_stamp: tuple[str, int, int, int] | None = None
_saved_writes = 0


def item_hash(url: str | None, title: str | None) -> str:
    """Stable hash identifying an item across renders and tabs."""
    key = (url or "").strip().lower() or (title or "").strip().lower()
    return hashlib.md5(key.encode("utf-8")).hexdigest()


def _file_stamp() -> tuple[str, int, int, int] | None:
    """Identify the current content of the saved file, or None when it is not there."""
    try:
        stat = SAVED_FILE.stat()
    except OSError:
        return None
    return (str(SAVED_FILE), stat.st_mtime_ns, stat.st_size, _saved_writes)


def _snapshot() -> list[dict[str, Any]]:
    """The saved records as they are on disk right now (shared: read-only)."""
    global _saved_stamp
    stamp = _file_stamp()
    if stamp is None:
        return []
    if stamp != _saved_stamp:
        try:
            data = json.loads(SAVED_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []  # not cached: a file that gets fixed is picked up
        _saved_cache[:] = data if isinstance(data, list) else []
        _saved_stamp = stamp
    return _saved_cache


def load_saved() -> list[dict[str, Any]]:
    """Return the saved items list (newest first), tolerating a missing file.

    The file is read again only when it changed; callers get their own
    records, free to modify.
    """
    return [dict(record) for record in _snapshot()]


def is_saved(h: str) -> bool:
    """Check whether an item hash is currently saved."""
    return any(item.get("hash") == h for item in _snapshot())


NOTHING_CHANGED = "nothing was changed, and the file is left as it is"


def _records_to_write() -> list[dict[str, Any]]:
    """The saved records as the file holds them, read again right before they are written with one more or one fewer.

    A file that is not there gives an empty list: the first star. A file that is there and cannot be read whole, or that
    holds no list of records, ends the toggle with an error. Until 2026-12-09 such a file was taken as empty, and the
    click that followed wrote it again with that one record alone: every other star was lost (found by the census of
    T-496 outside ``src/etl``). The stars are the user's own work, and nowhere else. The page keeps reading the file
    the lenient way (``_snapshot``): a file that cannot be read shows no star.

    Raises:
        ETLError: The file is there and cannot be read whole, or holds no list of records.
    """
    if _file_stamp() is None:
        return []
    try:
        data = json.loads(SAVED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # not text, or cannot be opened
        raise ETLError(f"The saved items file is there and cannot be read whole ({error_text(exc)}): {NOTHING_CHANGED}") from exc
    if not isinstance(data, list) or not all(isinstance(record, dict) for record in data):
        raise ETLError(f"The saved items file is there and holds no list of records: {NOTHING_CHANGED}")
    return data


def toggle_saved(item: dict[str, Any]) -> bool:
    """Star or unstar an item; returns the new saved state.

    The new list goes to a temporary sibling first and ``replace_file`` then moves it over the real file (T-504):
    ``os.replace`` is atomic, so a process dying mid-write cannot tear the file and make the next toggle refuse
    what this one broke. A failed write or move leaves the previous bytes whole, sweeps the temporary file away,
    and answers False.

    Args:
        item: Dict with at least ``url`` or ``title``; ``source`` and ``tab``
            optional (``tab`` records the originating dashboard tab).

    Raises:
        ETLError: The saved file is there and cannot be read whole, or holds no list of records; nothing was changed.
    """
    global _saved_writes
    h = item_hash(item.get("url") or item.get("link"), item.get("title") or item.get("name"))
    with _lock:
        saved = _records_to_write()
        remaining = [s for s in saved if s.get("hash") != h]
        if len(remaining) == len(saved):
            record = {
                "hash": h,
                "title": str(item.get("title") or item.get("name") or ""),
                "url": item.get("url") or item.get("link"),
                "source": item.get("source_display_name") or item.get("source") or "",
                "saved_at": utc_stamp(utc_now().replace(microsecond=0)),  # to the second, in UTC with its zone (T-409)
                "tab": str(item.get("tab") or ""),
            }
            saved.insert(0, record)
            new_state = True
        else:
            saved = remaining
            new_state = False
        temporary = SAVED_FILE.with_name(f"{SAVED_FILE.name}.tmp")
        try:
            SAVED_FILE.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
            replace_file(temporary, SAVED_FILE)
        except OSError as e:
            with contextlib.suppress(OSError):
                temporary.unlink(missing_ok=True)
            logger.error(f"Could not write the saved items file: {error_text(e)}")
            return False
        _saved_writes += 1
    return new_state


def saved_when(raw: object) -> str:
    """The moment an item was saved, on the clock of Madrid: ``28 ago 2026 19:48``.

    A stamp that carries its zone is converted, as every record written since T-409. One without it keeps the wall
    clock it was written with: this file dated its items with the clock of the machine, Madrid's in the container,
    until that day, and those records read the hour their user saw. The month is named in Spanish and the day carries
    no zero, as on the other tabs: ``%b`` of ``strftime`` answers in the locale of the process.

    Args:
        raw: The ``saved_at`` of a record, as the file holds it.

    Returns:
        The moment for the page, or the text itself when it is empty or names no moment.
    """
    text = str(raw or "").strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None
    except ValueError:
        moment = None
    if moment is None:
        return text
    moment = moment.astimezone(_MADRID) if moment.tzinfo is not None else moment
    return f"{moment.day} {MONTHS_ES[moment.month - 1]} {moment.year} {moment:%H:%M}"


def lookup_candidate(h: str) -> dict[str, Any] | None:
    """Resolve the record for a star toggle.

    The saved file wins (once saved the record there is complete, including
    the original title/url/source/tab); the render-time registry is the
    fallback for a first star whose button was rendered this session.
    """
    record = next((s for s in load_saved() if s.get("hash") == h), None)
    if record is None:
        record = SAVE_CANDIDATES.get(h)
    return record


def register_candidate(item: dict[str, Any], tab: str = "") -> str:
    """Register an item for a later star toggle and return its hash.

    A toggle only ever receives the hash, so the full record has to be
    kept from the render that showed the star.
    """
    h = item_hash(item.get("url") or item.get("link"), item.get("title") or item.get("name"))
    SAVE_CANDIDATES[h] = {**item, "tab": tab}
    return h


def save_button(item: dict[str, Any], btn_type: str, tab: str = "", class_name: str = "ms-1 p-0 border-0") -> dbc.Button:
    """Build the ⭐/☆ toggle button for one item (pattern-matching id per hash).

    Also registers the item in :data:`SAVE_CANDIDATES` so the toggle callback
    can persist a full record on the first star.

    Args:
        item: Dict with at least ``url``/``link`` or ``title``/``name``.
        btn_type: Per-tab pattern id type (e.g. ``"kg-save-btn"``).
        tab: Tab key stored on the saved record (e.g. ``"news"``).
        class_name: Button classes; the margin side depends on whether the
            star leads or trails its row.

    Returns:
        The dbc.Button with the saved state rendered for load time.
    """
    h = register_candidate(item, tab)
    saved = is_saved(h)
    return dbc.Button(
        "★" if saved else "☆",
        id={"type": btn_type, "hash": h},
        color="warning" if saved else "outline-secondary",
        size="sm",
        className=class_name,
        title="Quitar de guardados" if saved else "Guardar para luego",
    )


def toggle_response(h: str) -> tuple[Any, Any, Any]:
    """Toggle saved state for ``h`` and return the button (children, color, title)."""
    try:
        record = lookup_candidate(h)
        if record is None:
            return dash.no_update, dash.no_update, dash.no_update
        if toggle_saved(record):
            return "★", "warning", "Quitar de guardados"
        return "☆", "outline-secondary", "Guardar para luego"
    except Exception as e:
        logger.error(f"Error computing saved-item toggle response: {error_text(e)}\n{error_frames(e)}")
        return dash.no_update, dash.no_update, dash.no_update


def register_save_toggle_callback(app: dash.Dash, btn_type: str) -> None:
    """Register the star/unstar callback for one tab's button type.

    One pattern-matching (MATCH) callback per ``btn_type``, targeting only
    that type's buttons: children/color/title are new outputs, so no existing
    controller callback is touched.
    """

    @app.callback(
        Output({"type": btn_type, "hash": dash.MATCH}, "children"),
        Output({"type": btn_type, "hash": dash.MATCH}, "color"),
        Output({"type": btn_type, "hash": dash.MATCH}, "title"),
        Input({"type": btn_type, "hash": dash.MATCH}, "n_clicks"),
        prevent_initial_call=True,
    )
    def _toggle_saved_item(n_clicks: int | None):
        # Dash runs a pattern-matching callback for every button inserted into
        # the page, even with prevent_initial_call=True; those calls carry no
        # click, and toggling on them starred rows nobody clicked.
        if not n_clicks:
            return dash.no_update, dash.no_update, dash.no_update
        return toggle_response(dash.ctx.triggered_id.hash)
