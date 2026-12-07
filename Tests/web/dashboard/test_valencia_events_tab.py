"""The Valencia Events tab: a table one can filter, order and page (T-143).

The layout is rendered through Dash (a real app serves it the way the renderer receives it, /_dash-layout), and the
callbacks are called the way the browser calls them, POST /_dash-update-component on that app through Flask's test
client (see Tests/web/dashboard/test_inserted_buttons.py), so ``dash.ctx`` is Dash's own and not a mock.

Fixtures only: ``load_valencia_events`` and ``load_sources_status`` are replaced, so nothing under data/ is read.
"""

import inspect
import json
import re
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import dash_table, dcc, html

from src.web.dashboard.components import saved_items
from src.web.dashboard.components import valencia_events_new_tab as vet

MADRID = ZoneInfo("Europe/Madrid")
# A Saturday morning: the weekend is today and tomorrow, the week ends tomorrow, the month in two days.
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=MADRID)
TODAY = NOW.date()
CET = "+01:00"
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
JS_PATH = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets" / "js" / "valencia_state.js"


def _iso(day: int) -> str:
    return (TODAY + timedelta(days=day)).isoformat()


def _event(title: str, day: int | None, *, hour: str = "", last_day: int | None = None, category: str = "otro", price: float | None = None, detected: float | None = None, **extra) -> dict:
    """An event as the ETL of T-143 stores it: aware ISO moments, and the readable local form next to them.

    ``day`` and ``last_day`` are offsets from today; ``day=None`` is an event without a date. ``detected`` is the
    moment of the first detection, in hours before ``NOW``; ``None`` leaves the record without a stamp, as in the
    files written before T-143.
    """
    if day is None:
        start_date, start_at, end_at = "", "", ""
    elif hour:
        start_date = _iso(day)
        start_at = f"{start_date}T{hour}:00{CET}"
        end_at = f"{_iso(last_day)}T04:00:00{CET}" if last_day is not None else ""  # a night ends at 04:00
    else:
        start_date = _iso(day)
        start_at = f"{start_date}T00:00:00{CET}"
        end_at = f"{_iso(day + 1 if last_day is None else last_day + 1)}T00:00:00{CET}"  # all-day: the midnight after the last day
    moment = datetime.fromisoformat(start_at) if start_at else None
    event = {
        "title": title,
        "url": f"https://example.invalid/{title.lower().replace(' ', '-')}",
        "source": "fixture",
        "category": category,
        "description": "",
        "start_date": start_date,
        "end_date": _iso(last_day) if last_day is not None else "",
        "venue": "",
        "address": "",
        "price": price,
        "price_info": "",
        "is_free": price == 0,
        "tags": [],
        "start_at": start_at,
        "end_at": end_at,
        "all_day": not hour,
    }
    if moment is not None:
        event["start_local"] = f"{WEEKDAYS[moment.weekday()]} {moment:%d/%m/%Y}" + (f" · {moment:%H:%M}" if hour else "")
    if detected is not None:
        event["first_detected_at"] = (NOW - timedelta(hours=detected)).isoformat()
    event.update(extra)
    return event


T = {
    "A": "Concierto en Ruzafa",
    "B": "Taller de cerámica",
    "C": "Feria Horeq",
    "D": "IVAM permanente",
    "E": "Visita al Mercado Central",
    "F": "Partido de baloncesto",
    "G": "Meetup de Python",
    "H": "Ciclo de cine",
    "I": "Próximamente, sin fecha",
    "J": "El dragón",
    "K": "Sesión de ayer",
    "L": "Noche larga",
    "M": "Festival de luz",
}

EVENTS = [
    _event(T["A"], 0, hour="20:00", category="música", price=12.5, detected=72, venue="Sala Russafa", zone="Ruzafa"),
    _event(T["B"], 0, hour="12:00", category="infantil", price=0, detected=48, venue="Centre del Carme", zone="Ciutat Vella", description="Taller gratis de cerámica, con inscripción"),
    _event(T["C"], 3, last_day=4, category="ferias", detected=1, venue="Feria Valencia", address="Av. de les Fires, 4", zone="Paterna"),
    _event(T["D"], -30, last_day=60, category="arte", detected=240, venue="IVAM", zone="Ciutat Vella", tags=["permanente"]),
    _event(T["E"], 1, hour="10:00", category="visitas y rutas", price=0, detected=0.5, venue="Mercado Central", zone="Ciutat Vella", metadata={"source_label": "Ajuntament"}),
    _event(T["F"], 20, hour="18:30", category="deporte", price=15, detected=24, venue="Roig Arena", zone="Quatre Carreres", price_max=60),
    _event(T["G"], 2, hour="19:00", category="tech", price=0, detected=0, venue="Cowork Ruzafa", zone="Ruzafa"),
    _event(T["H"], 40, hour="17:00", category="cine", detected=100, venue="Filmoteca"),
    _event(T["I"], None, detected=50),
    _event(T["J"], 1, hour="17:00", category="infantil", price=6, detected=200, venue="Escalante", zone="Extramurs", description="Teatro para niños de 4 a 9 años"),
    _event(T["K"], -1, hour="20:00", detected=300, venue="Sala Velvet"),  # over yesterday: never listed
    _event(T["L"], 0, hour="23:00", last_day=1, category="música", venue="Sala Midnight"),  # no stamp: an older file
    _event(T["M"], -2, last_day=2, category="fiestas", price=0, detected=300, venue="Jardín del Turia", zone="Pla del Real"),  # began on Thursday, still on
]


def _names(keys: str) -> list[str]:
    """The titles of the events ``keys`` names, in that order."""
    return [T[key] for key in keys]


def _titles(events: list[dict]) -> list[str]:
    return [event["title"] for event in events]


def _under(period: str = "all", **filters) -> list[str]:
    """What the filters let through among EVENTS, as a set of titles."""
    return set(_titles(vet.apply_filters(EVENTS, now=NOW, period=period, **filters)))


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in EVENTS])
    monkeypatch.setattr(vet, "load_sources_status", lambda: {})
    monkeypatch.setattr(vet, "_now", lambda: NOW)
    # The stars of the tab write data/garden/saved_items.json through saved_items: never the file of the checkout.
    monkeypatch.setattr(saved_items, "SAVED_FILE", tmp_path / "garden" / "saved_items.json")
    saved_items.SAVE_CANDIDATES.clear()
    yield
    saved_items.SAVE_CANDIDATES.clear()


# --- reading a rendered tree -------------------------------------------------------------------------


def _props(node) -> dict:
    """The props of a Dash component, as Dash serializes them."""
    return node.to_plotly_json()["props"]


HEAVY = (dcc.Graph, dash_table.DataTable, dbc.Table, html.Table)  # what the stylesheet skips a card for


def _tree(node) -> Iterator[object]:
    """Every component object of a tree, the root first."""
    yield node
    children = getattr(node, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            if not isinstance(child, str):
                yield from _tree(child)


def _walk(node):
    """Every props dict of a component tree, in document order; a tree as Dash serialized it in an answer goes the same way."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _walk(item)
    elif hasattr(node, "to_plotly_json"):
        yield from _walk(_props(node))
    elif isinstance(node, dict) and "props" in node:  # a serialized component: {"type": ..., "props": {...}}
        yield from _walk(node["props"])
    elif isinstance(node, dict):
        yield node
        yield from _walk(node.get("children"))


def _flat(node) -> list[str]:
    """Every text a component tree shows, the labels of its options included, in document order."""
    if hasattr(node, "to_plotly_json"):
        return _flat(_props(node))
    if isinstance(node, dict):
        return [text for key in ("props", "children", "options", "label") for text in _flat(node.get(key))]
    if isinstance(node, (list, tuple)):
        return [text for item in node for text in _flat(item)]
    if isinstance(node, bool) or node is None:
        return []
    return [str(node)]


def _texts(node) -> str:
    return " | ".join(_flat(node))


def _typed(node):
    """Every serialized component of a tree (``{"type", "props"}``), a rendered component or an answer alike."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _typed(item)
    elif hasattr(node, "to_plotly_json"):
        yield from _typed(node.to_plotly_json())
    elif isinstance(node, dict) and "type" in node and "props" in node:
        yield node
        yield from _typed(node["props"])
    elif isinstance(node, dict):
        yield from _typed(node.get("children"))


def _plain(node) -> str:
    """The text of a title, mark-up apart."""
    return "".join(_flat(node))


def _ids(node) -> list[str]:
    return [props["id"] for props in _walk(node) if isinstance(props.get("id"), str)]


def _find(node, comp_id: str) -> dict | None:
    """The props of the component ``comp_id``."""
    return next((props for props in _walk(node) if props.get("id") == comp_id), None)


def _rows(results) -> list[dict]:
    return [props for props in _walk(results) if props.get("className") == "wt-valencia-event"]


def _listed(results) -> list[str]:
    """The titles of the rows in the table, in order."""
    return [_plain(row["children"][0]) for row in _rows(results)]


def _buttons(pager) -> dict[str, dict]:
    return {props["id"]: props for props in _walk(pager) if props.get("id") in (vet.PREV_ID, vet.NEXT_ID)}


def _cards(row) -> list[tuple[str, str]]:
    """``(value, label)`` of every stat card."""
    texts = [_flat(props["children"])[0] for props in _walk(row) if props.get("className") in ("card-title mb-0", "card-text text-muted small mb-0")]
    return list(zip(texts[0::2], texts[1::2], strict=True))


def _options(layout, comp_id: str) -> list[tuple[str, object]]:
    return [(option["label"], option["value"]) for option in _find(layout, comp_id)["options"]]


# --- the layout --------------------------------------------------------------------------------------


def test_the_layout_has_every_control_and_its_labels_are_spanish() -> None:
    layout = vet.render_valencia_events_tab()

    ids = _ids(layout)
    for comp_id in (
        vet.SEARCH_ID,
        vet.SEARCH_CLEAR_ID,
        vet.PERIOD_ID,
        vet.FROM_ID,
        vet.TO_ID,
        vet.RANGE_ROW_ID,
        vet.CATEGORY_ID,
        vet.ZONE_ID,
        vet.SOURCE_ID,
        vet.FREE_ID,
        vet.ONLY_NEW_ID,
        vet.ONGOING_ID,
        vet.SORT_ID,
        vet.PER_PAGE_ID,
        vet.CLEAR_ID,
        vet.RESULTS_ID,
        vet.PAGER_ID,
        vet.PREV_ID,
        vet.NEXT_ID,
        vet.PAGE_STORE_ID,
        vet.LAST_VISIT_ID,
        vet.NEW_BOX_ID,
        vet.NOTICE_ID,
        vet.SHOW_ALL_ID,
        vet.MARK_SEEN_ID,
        vet.SHOW_PERMANENT_ID,
        vet.PREFS_ID,
        vet.STATS_ID,
        vet.STRIP_ID,
        vet.TODAY_ID,
    ):
        assert comp_id in ids, comp_id
    texts = _texts(layout)
    for label in ("Valencia Events", "Buscar", "Cuándo", "Orden", "Por página", "Desde", "Hasta", "Categoría", "Zona", "Fuente", "Limpiar filtros", "Solo gratis", "Solo los nuevos desde mi última visita", "Incluir lo que ya ha empezado", "Mostrar ofertas permanentes", "Marcar como vistos"):
        assert label in texts, label
    assert _find(layout, vet.SEARCH_ID)["placeholder"] == "Nombre, lugar, categoría… (vale sin tildes)"
    for option in ("Próximos 7 días", "Hoy", "Este fin de semana", "Esta semana", "Este mes", "Rango personalizado", "Todas las fechas"):
        assert option in texts, option
    for option in ("Fecha: más cercano primero", "Fecha: más lejano primero", "Precio: más barato primero", "Precio: más caro primero", "Detectados hace menos tiempo"):
        assert option in texts, option
    for header in ("Evento", "Cuándo", "Dónde", "Precio", "Categoría"):
        assert header in texts, header
    for leftover in ("Showing", "Free Events", "Upcoming Events", "Total Events", "All Events", "Search", "N/D", "Venue", "Price"):
        assert leftover not in texts, leftover


def test_the_default_view_lists_what_starts_in_the_next_seven_days() -> None:
    layout = vet.render_valencia_events_tab()

    results = _find(layout, vet.RESULTS_ID)["children"]
    assert _listed(results) == _names("BALEJGC")  # by start: the hour today, then tomorrow...
    assert _flat(results[0]) == ["7 eventos", " · 3 gratis"]
    assert _flat(_find(layout, vet.PAGER_ID)) == ["« Anterior", "Mostrando 1–7 de 7 · Página 1 de 1", "Siguiente »"]
    # The exhibition that began a month ago, the festival that began on Thursday, the undated one and what is over are not in it.
    assert not _under("week7") & set(_names("DIMK"))
    assert _find(layout, vet.RANGE_ROW_ID)["hidden"] is True
    assert _find(layout, vet.NEW_BOX_ID)["hidden"] is True
    # A permanent offer is hidden until the switch shows it (T-219).
    assert _find(layout, vet.SHOW_PERMANENT_ID)["value"] == []
    assert "oferta permanente" not in _texts(layout)


def test_the_options_carry_the_count_of_the_events_still_on() -> None:
    layout = vet.render_valencia_events_tab()

    categories = _options(layout, vet.CATEGORY_ID)
    assert categories[:4] == [("Todas las categorías", "all"), ("infantil (2)", "infantil"), ("música (2)", "música"), ("cine (1)", "cine")]
    assert categories[-1] == ("visitas y rutas (1)", "visitas y rutas")
    assert "Sesión de ayer" not in _flat(layout)  # what is over counts nowhere
    assert "arte" not in [value for _, value in categories]  # the only exhibition is a permanent offer, hidden by default
    zones = _options(layout, vet.ZONE_ID)
    assert zones[:3] == [("Todas las zonas", "all"), ("Ciutat Vella (2)", "Ciutat Vella"), ("Ruzafa (2)", "Ruzafa")]
    assert zones[-1] == ("(sin zona) (3)", vet.NO_ZONE)  # the events that name no zone, last
    assert [label for label, _ in zones[3:-1]] == ["Extramurs (1)", "Paterna (1)", "Pla del Real (1)", "Quatre Carreres (1)"]
    # With the offers shown, the exhibition counts again.
    shown = vet._filters_bar(EVENTS, NOW, include_permanent=True)
    assert ("arte (1)", "arte") in _options(shown, vet.CATEGORY_ID) and ("Ciutat Vella (3)", "Ciutat Vella") in _options(shown, vet.ZONE_ID)


def test_the_stat_cards_count_over_every_event_still_on() -> None:
    assert _cards(vet._stat_cards(EVENTS, NOW)) == [("11", "Eventos próximos"), ("4", "Gratis"), ("3", "Empiezan hoy"), ("5", "Este fin de semana")]
    assert _cards(vet._stat_cards(EVENTS, NOW, include_permanent=True))[0] == ("12", "Eventos próximos")  # the permanent offer counts when shown
    # Without one price, a 0 would read as "nothing is free": the card says there is no data.
    assert _cards(vet._stat_cards([_event("Sin precio", 1), _event("Otro", 2)], NOW))[1] == ("—", "Gratis (sin datos de precio)")


def test_the_stat_cards_are_never_skipped_by_the_performance_guard() -> None:
    # The stylesheet skips an off-screen card that holds a table, a plot or a map and stands 720 px in its place; one that holds
    # none is drawn with the page (T-315; T-266 had opted these out inline). 84 to 110 px tall, they must hold nothing heavy: a
    # table in one would put it back under the guard, and WebKit drew them a frame late, 638 px under a pointer about to click.
    cards = [node for node in _tree(vet._stat_cards(EVENTS, NOW)) if isinstance(node, dbc.Card)]
    assert len(cards) == 4 and not [node for card in cards for node in _tree(card) if isinstance(node, HEAVY)]


def test_dates_are_the_readable_local_form() -> None:
    assert vet._when_text(EVENTS[0]) == "sáb 28/11/2026 · 20:00"
    assert vet._when_text(EVENTS[2]) == "mar 01/12/2026 – 02/12/2026"  # an all-day span: the last day
    assert vet._when_text(EVENTS[11]) == "sáb 28/11/2026 · 23:00 – 04:00"  # a night that ends after midnight
    assert vet._when_text(EVENTS[3]) == "jue 29/10/2026 – 27/01/2027"
    assert vet._when_text(EVENTS[8]) == "N/A"  # without a date, the rule that always applied
    # What began before today says so when it is listed, with its last day when the source gives one. The moment
    # comes in parts that each keep one line, joined by a space: the text reads the same.
    assert "".join(_flat(vet._when_cell(EVENTS[3], NOW))) == "jue 29/10/2026 – 27/01/2027 · en curso hasta 27/01/2027"
    assert "".join(_flat(vet._when_cell(EVENTS[12], NOW))) == "jue 26/11/2026 – 30/11/2026 · en curso hasta 30/11/2026"
    assert "".join(_flat(vet._when_cell(EVENTS[0], NOW))) == "sáb 28/11/2026 · 20:00"


def test_the_moment_of_a_row_comes_in_parts_that_each_keep_one_line() -> None:
    """The day, its hour and how long it runs: each part keeps its line, and the parts wrap between them only beside the calendar."""
    assert vet._when_pieces(EVENTS[11]) == ["sáb 28/11/2026", "· 23:00", "– 04:00"]  # a night that ends after midnight
    assert vet._when_pieces(EVENTS[2]) == ["mar 01/12/2026", "– 02/12/2026"]  # an all-day span
    assert vet._when_pieces(EVENTS[0]) == ["sáb 28/11/2026", "· 20:00"]
    assert vet._when_pieces(EVENTS[8]) == ["N/A"]
    for event in (EVENTS[0], EVENTS[2], EVENTS[3], EVENTS[11]):
        assert " ".join(vet._when_pieces(event)) == vet._when_text(event)
    parts = [props for props in _walk(vet._when_cell(EVENTS[11], NOW)) if isinstance(props.get("children"), str) and props.get("className") == "valencia-when-part"]
    assert [props["children"] for props in parts] == ["sáb 28/11/2026", "· 23:00", "– 04:00"]
    assert any(props.get("className") == "valencia-when" for props in _walk(vet._when_cell(EVENTS[11], NOW))), "the parts sit in one wrapper, the one the stylesheet switches"
    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    together = re.search(r"html body #valencia-results \.valencia-when,\s*html body #valencia-results \.valencia-when-part \{([^}]*)\}", css)
    assert together is not None and "white-space: nowrap" in together.group(1), "in every view but one, the parts stay on one line"
    beside = re.search(r"@media \(min-width: 992px\) \{\s*html body #valencia-cal-col:not\(\.d-none\) ~ #valencia-results-col \.valencia-when \{([^}]*)\}", css)
    assert beside is not None and "white-space: normal" in beside.group(1), "from 992 px on, beside the calendar, they wrap between them"
    assert "#valencia-cal-col:not(.d-none) ~ #valencia-results-col table td:nth-child(2)" in css and "min-width: 9rem" in css  # there the title keeps nine rem


def test_rows_carry_the_first_detection_for_the_script() -> None:
    layout = vet.render_valencia_events_tab()

    stamps = {event["title"]: event.get("first_detected_at") for event in EVENTS}
    rows = _rows(_find(layout, vet.RESULTS_ID)["children"])
    assert {_plain(row["children"][0]): row.get("data-valencia-detected") for row in rows} == {title: stamps[title] for title in _names("BALEJGC")}
    # An event of an older file has no stamp: no attribute, so the script leaves it alone.
    assert "data-valencia-detected" not in _props(vet._event_cell({"title": "Viejo", "start_date": "28/11/2026"}))


def test_a_long_price_text_wraps_and_stops_at_three_lines() -> None:
    """A short price text («Anticipada: 20€», «Entrada libre») keeps its line like an amount. A long one («Anticipada: 10€ / Taquilla: 12€ / …», up to 77 characters at Loco Club) wraps at its spaces when the column is narrow: on one line it asked for 340 px and pushed the table past its width. It stops at three lines, the whole text in the tooltip of the cell."""

    tiers = "Anticipada: 10€ / Taquilla: 12€ / Menores de 25 años: gratis / Socios: gratis"
    long_cell = _props(vet._price_cell({"price_info": tiers}))
    assert "text-nowrap" not in long_cell["className"] and "valencia-price-text" in long_cell["className"]
    assert long_cell["title"] == tiers  # what the clamp leaves out stays one hover away
    short_cell = _props(vet._price_cell({"price_info": "Anticipada: 20€"}))
    assert "text-nowrap" in short_cell["className"] and "valencia-price-text" in short_cell["className"] and not short_cell.get("title"), "a short text keeps its line and needs no tooltip"
    assert "text-nowrap" in _props(vet._price_cell({"price": 15, "price_max": 60}))["className"] and "text-nowrap" in _props(vet._price_cell({"price": 12.5}))["className"]
    clamp = re.search(r"html body #valencia-results td \.valencia-price-text \{([^}]*)\}", MAP_CSS_PATH.read_text(encoding="utf-8"))
    assert clamp is not None and "-webkit-line-clamp: 3" in clamp.group(1) and "overflow: hidden" in clamp.group(1), "three lines, then an ellipsis"
    assert "background-color: transparent" in clamp.group(1), "a box of its own: it must not paint over the stripes of the table"
    # The flag of that declaration went with T-331: the stripes paint the cell, never the text, and no other sheet
    # styles the price text, so nothing rivals the declaration (measured on the rendered rows).
    painters = [path.name for path in MAP_CSS_PATH.parent.parent.rglob("*.css") if path != MAP_CSS_PATH and "valencia-price-text" in path.read_text(encoding="utf-8")]
    assert not painters, f"another sheet styles the price text ({painters}): the clamp's box may need its flag back"


def test_what_the_cells_say() -> None:
    assert _texts(vet._price_cell({"price": 0})) == "Gratis"
    assert _texts(vet._price_cell({"price": 12.5})) == "12,5 €"
    assert _texts(vet._price_cell({"price": 15, "price_max": 60})) == "15 € – 60 €"
    assert _texts(vet._price_cell({"price": 1234})) == "1.234 €"
    assert _texts(vet._price_cell({"price": None})) == "—"  # never a guess
    assert _props(vet._price_cell({"price": None}))["title"] == "La fuente no indica el precio"
    assert _texts(vet._price_cell({"price": None, "price_info": "Consultar"})) == "Consultar"  # what the source prints
    assert _texts(vet._price_cell({"is_free": True})) == "Gratis"  # an older file: the source said it is free

    assert _texts(vet._where_cell({"venue": "Feria Valencia", "address": "Av. de les Fires, 4", "zone": "Paterna"})) == "Feria Valencia | Av. de les Fires, 4 | Paterna"
    assert _texts(vet._where_cell({"venue": "Roig Arena", "address": "Roig Arena"})) == "Roig Arena"  # the address repeats the venue
    assert _texts(vet._where_cell({})) == "—"
    assert _texts(vet._event_cell({"title": "Ciclo", "metadata": {"carried_over": True, "source_label": "Filmoteca"}})) == "Ciclo | sin confirmar | Fuente: Filmoteca"
    assert _texts(vet._event_cell({"title": "Sin enlace"})) == "Sin enlace"
    assert _texts(vet._category_cell({"category": "música"})) == "música"
    assert _texts(vet._category_cell({})) == "otro"


def test_a_description_is_plain_text_and_cut_short() -> None:
    cell = vet._event_cell({"title": "Largo", "description": "<p>" + "x" * 400})

    shown = _flat(_props(cell)["children"][1])[0]
    assert shown.startswith("x") and len(shown) == 180 and shown.endswith("…")


def test_the_search_term_is_marked_in_the_title_and_the_place() -> None:
    title = _props(vet._event_cell(EVENTS[0], "concierto"))["children"][0]
    marked = [child for props in _walk(title) for child in props.get("children", []) if hasattr(child, "to_plotly_json") and child.to_plotly_json()["type"] == "Mark"]
    assert [_texts(mark) for mark in marked] == ["Concierto"]
    assert _plain(title) == T["A"]
    assert _plain(_props(vet._where_cell(EVENTS[0], "rusafa"))["children"][0]) == "Sala Russafa"


def test_an_older_file_still_renders() -> None:
    older = [
        {"title": "Legacy tarde", "url": "https://example.invalid/legacy", "start_date": "2026-11-28T19:30:00", "date_text": "2026-11-28T19:30:00", "end_date": "", "is_free": True},
        {"title": "Legacy mañana", "start_date": "29/11/2026", "end_date": "30/11/2026", "is_free": False, "venue": "MUVa"},
    ]

    assert vet._when_text(older[0]) == "sáb 28/11/2026 · 19:30"
    assert vet._when_text(older[1]) == "dom 29/11/2026 – 30/11/2026"
    assert _titles(vet.apply_filters(older, now=NOW)) == ["Legacy tarde", "Legacy mañana"]
    assert _texts(vet._price_cell(older[0])) == "Gratis"
    assert "data-valencia-detected" not in _props(vet._event_cell(older[0]))
    assert _texts(vet._category_cell(older[0])) == "otro"
    assert vet.new_since(older, NOW - timedelta(days=10), NOW) == []  # no stamp: never "new"


def test_the_moment_of_an_event_is_read_on_the_clock_its_text_says() -> None:
    """T-428: ``_parse_event_moment`` reads the date of an event by hand on purpose, and stays so.

    A timestamp without a zone is the wall clock of València (``read_stamp()`` would take it for UTC, an hour or two off);
    one with its zone is the instant it names; a day alone is no moment.
    """
    aware = datetime(2026, 11, 28, 20, 30, tzinfo=MADRID)  # Madrid is an hour ahead of UTC that day: 19:30 UTC is 20:30 there

    assert vet._parse_event_moment("2026-11-28T19:30:00") == datetime(2026, 11, 28, 19, 30)
    assert vet._parse_event_moment("2026-11-28T20:30:00+01:00") == vet._parse_event_moment("2026-11-28T14:30:00-05:00") == aware
    assert vet._parse_event_moment("2026-11-28T20:30:00+01:00[Europe/Madrid]") == vet._parse_event_moment("2026-11-28T19:30:00Z")
    assert vet._parse_event_moment("2026-11-28") is None and vet._parse_event_moment("") is None


def test_without_events_the_tab_says_so_and_shows_no_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [])
    layout = vet.render_valencia_events_tab()

    assert "Todavía no hay eventos de València" in _texts(layout)
    ids = _ids(layout)
    for comp_id in (vet.SEARCH_ID, vet.RESULTS_ID, vet.PAGER_ID, vet.NEW_BOX_ID, "valencia-ics-export-btn", "valencia-ics-events"):
        assert comp_id not in ids, comp_id  # no filters to use and nothing to export


def test_the_status_line_names_the_agendas_that_did_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    def _status(*sources: dict) -> None:
        monkeypatch.setattr(vet, "load_sources_status", lambda: {"updated_at": "2026-11-28T06:24:10+01:00", "events": 522, "sources": list(sources)})

    _status({"label": "Ajuntament", "status": "ok"}, {"label": "Filmoteca", "status": "failed"})
    assert _flat(vet._source_status_note()) == ["1 de 2 agendas respondieron · datos del sáb 28/11/2026 · 06:24", " · ", "no se pudo leer: ", "Filmoteca"]
    _status({"label": "Ajuntament", "status": "ok"})
    assert _flat(vet._source_status_note()) == ["1 de 1 agendas respondieron · datos del sáb 28/11/2026 · 06:24"]
    monkeypatch.setattr(vet, "load_sources_status", lambda: {})
    assert vet._source_status_note() == ""


def test_the_status_line_tells_a_refused_or_changed_page_from_nothing_published(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ETL says which is which since T-219: the line repeats it, and the detail of the source is the tooltip."""
    changed = "https://filmoteca.example.invalid/programacion answered but showed no div.actividad: the page changed, or lists nothing"
    monkeypatch.setattr(
        vet,
        "load_sources_status",
        lambda: {
            "updated_at": "2026-11-28T06:24:10+01:00",
            "sources": [
                {"label": "Ajuntament", "status": "ok", "detail": ""},
                {"label": "Filmoteca", "status": "failed", "detail": changed},
                {"label": "Meetup", "status": "blocked", "detail": "HTTP 403 from www.meetup.com: https://www.meetup.com/es-ES/find/"},
                {"label": "IVAM", "status": "empty", "detail": "answered with its listing intact and no event (nothing published)"},
                {"label": "Viejo", "status": ""},
            ],
        },
    )

    note = vet._source_status_note()
    assert _flat(note) == [
        "2 de 5 agendas respondieron · datos del sáb 28/11/2026 · 06:24",  # an agenda with nothing published answered all the same
        " · ",
        "no se pudo leer: ",
        "Filmoteca",
        " · ",
        "rechazó la petición: ",
        "Meetup",
        " · ",
        "sin datos de: ",
        "Viejo",
        " · ",
        "sin eventos publicados: ",
        "IVAM",
    ]
    # The detail of the ETL is the tooltip of its agenda, in the order of the groups.
    assert [props["title"] for props in _walk(note) if "title" in props] == [changed, "HTTP 403 from www.meetup.com: https://www.meetup.com/es-ES/find/", "answered with its listing intact and no event (nothing published)"]
    warned = [props.get("className") for props in _walk(note) if isinstance(props.get("className"), str) and props["className"].startswith("text-")]
    assert warned == ["text-warning", "text-warning", "text-warning", "text-muted"]  # nothing published is no warning


def test_the_ics_export_button_counts_what_starts_today_or_later() -> None:
    layout = vet.render_valencia_events_tab()

    assert "⬇ .ics (9)" in _texts(layout)
    assert "valencia-ics-export-btn" in _ids(layout)


def test_the_layout_has_no_duplicate_ids() -> None:
    ids = _ids(vet.render_valencia_events_tab())

    assert len(ids) == len(set(ids))


def test_the_search_box_and_the_two_dates_send_their_value_after_a_pause() -> None:
    """Every field one types in sends its value after a pause, a day picked in the calendar included.

    A debounce of True sends a date only when the field loses focus or gets Enter, and the native calendar
    leaves the focus in the field: the table kept the old list until the user clicked somewhere else, while
    every select next to it had answered at once.
    """
    layout = vet.render_valencia_events_tab()

    typed = {props["id"]: props["debounce"] for props in _walk(layout) if props.get("id") in (vet.SEARCH_ID, vet.FROM_ID, vet.TO_ID) and "debounce" in props}
    assert typed == {vet.SEARCH_ID: vet.DEBOUNCE_MS, vet.FROM_ID: vet.DEBOUNCE_MS, vet.TO_ID: vet.DEBOUNCE_MS}
    assert isinstance(vet.DEBOUNCE_MS, int) and vet.DEBOUNCE_MS > 0


# --- the filters -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("period", "expected"), [("today", "ABL"), ("weekend", "ABLEJ"), ("this_week", "ABLEJ"), ("this_month", "ABEGJL"), ("week7", "ABLEJGC"), ("all", "ABCEFGHIJL")])
def test_each_period_lets_through_the_events_that_start_in_it(period: str, expected: str) -> None:
    assert _under(period) == set(_names(expected))


@pytest.mark.parametrize(("period", "expected"), [("today", (TODAY, TODAY)), ("this_week", (TODAY, date(2026, 11, 29))), ("this_month", (TODAY, date(2026, 11, 30))), ("all", (TODAY, None)), ("week7", (TODAY, date(2026, 12, 4)))])
def test_each_period_covers_the_days_it_names(period: str, expected: tuple) -> None:
    assert vet._window(period, TODAY, None, None) == expected


@pytest.mark.parametrize(("today", "saturday"), [(date(2026, 11, 23), date(2026, 11, 28)), (date(2026, 11, 27), date(2026, 11, 28)), (date(2026, 11, 28), date(2026, 11, 28)), (date(2026, 11, 29), date(2026, 11, 28)), (date(2026, 12, 1), date(2026, 12, 5))])
def test_the_weekend_is_always_saturday_and_sunday_of_the_current_week(today: date, saturday: date) -> None:
    assert vet._window("weekend", today, None, None) == (saturday, saturday + timedelta(days=1))


def test_on_sunday_the_weekend_is_yesterday_and_today_minus_what_is_over() -> None:
    sunday = datetime(2026, 11, 29, 10, 0, tzinfo=MADRID)
    kept = vet.apply_filters(EVENTS, now=sunday, period="weekend")

    assert _titles(kept) == _names("EJ")  # Saturday's concert and the night that ended at 04:00 are over


def test_a_custom_range_uses_the_two_dates_and_can_be_open_at_one_end() -> None:
    everything = lambda **filters: _under("custom", **filters)  # noqa: E731

    assert everything(date_from="2026-12-01", date_to="2026-12-20") == set(_names("CF"))
    assert everything(date_from="2026-12-20", date_to="2026-12-01") == set(_names("CF"))  # reversed: the same days
    assert everything(date_from="2026-12-15") == set(_names("FHI"))  # no last day: the undated one fits too
    assert everything(date_to="2026-11-29") == set(_names("ABLEJ"))  # no first day: from today
    assert everything() == set(_names("ABLEJGC"))  # nothing chosen yet: the default week
    assert everything(date_from="garbage", date_to="también") == set(_names("ABLEJGC"))
    # A range in the past keeps what began in it and is still on; what ended is gone.
    assert everything(date_from="2026-11-20", date_to="2026-11-27") == {T["M"]}
    assert everything(date_from="2026-11-20", date_to="2026-11-25") == set()


def test_what_began_earlier_is_listed_only_on_request() -> None:
    assert _under("week7", include_ongoing=True, include_permanent=True) == set(_names("ABLEJGCDM"))
    assert _under("today", include_ongoing=True, include_permanent=True) == set(_names("ABLDM"))
    assert _under("week7", include_ongoing=True, include_permanent=True, term="ivam") == {T["D"]}


# --- permanent offers (T-219) --------------------------------------------------------------------------


def test_permanent_offers_are_hidden_until_the_switch_shows_them() -> None:
    """A museum or a tour that runs all year is an offer, not an event: hidden by default, whatever the other filters."""
    assert T["D"] not in _under("week7", include_ongoing=True)
    assert T["D"] not in _under("all", include_ongoing=True)
    assert T["D"] not in _under("week7", include_ongoing=True, term="ivam", category="arte")
    assert T["D"] in _under("week7", include_ongoing=True, include_permanent=True)
    assert _under("week7", include_ongoing=True, include_permanent=True, term="ivam") == {T["D"]}
    # A file written before T-219 has the tag and not the flag: it reads the same.
    assert vet._is_permanent({"tags": ["permanente"]}) and vet._is_permanent({"is_permanent": True})
    assert not vet._is_permanent({"tags": ["otro"]}) and not vet._is_permanent({})
    # The row says what it is.
    row = vet._event_cell(EVENTS[3])
    assert "oferta permanente" in _texts(row)
    assert "oferta permanente" not in _texts(vet._event_cell(EVENTS[0]))


def test_what_is_over_is_never_listed_whatever_the_filters() -> None:
    assert T["K"] not in _under("all", include_ongoing=True)
    assert T["K"] not in _under("custom", date_from="2026-11-01", date_to="2026-11-30", include_ongoing=True)
    assert T["K"] not in _under("all", include_ongoing=True, include_permanent=True)  # the one way in is ``include_past`` (T-278, below)


def test_an_event_without_a_date_is_listed_only_when_the_window_has_no_last_day() -> None:
    assert T["I"] not in _under("week7") | _under("today") | _under("this_month") | _under("weekend")
    assert T["I"] in _under("all") and T["I"] in _under("custom", date_from="2026-12-15")
    assert T["I"] not in _under("custom", date_to="2027-01-01")


def test_category_zone_and_solo_gratis_narrow_the_list() -> None:
    assert _under(category="infantil") == set(_names("BJ"))
    assert _under(zone="Ruzafa") == set(_names("AG"))
    assert _under(zone=vet.NO_ZONE) == set(_names("HIL"))
    assert _under(free_only=True) == set(_names("BEG"))  # what states no price is not free
    assert _under(category="infantil", zone="Extramurs") == {T["J"]}  # both at once
    assert _under(category="tech", free_only=True) == {T["G"]}
    assert _under(category="música", free_only=True, zone="Ciutat Vella") == set()


# --- the source dropdown (T-219, finding 2) -------------------------------------------------------------


SOURCED = [
    _event("Concierto", 0, source="larambleta.com", metadata={"source_label": "La Rambleta"}),
    _event("Taller", 1, source="ivam.es", metadata={"source_label": "IVAM"}),
    _event("Cine", 2, source="ivam.es", metadata={"source_label": "IVAM"}),
    _event("Sin etiqueta", 3, source="otro.example"),
    _event("Terminado", -1, source="ivam.es", metadata={"source_label": "IVAM"}),
    _event("Museo permanente", -40, last_day=300, source="ivam.es", metadata={"source_label": "IVAM"}, is_permanent=True),
]


@pytest.fixture
def sourced(monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in SOURCED])
    return _app()


def test_fuente_lists_every_source_with_the_count_of_what_is_still_on() -> None:
    live = vet._live_events(SOURCED, NOW)
    assert _pairs(vet._source_options(live)) == [("Todas las fuentes", "all"), ("IVAM (2)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")]
    # The offers count when they are shown, as in the other two selects.
    assert ("IVAM (3)", "ivam.es") in _pairs(vet._source_options(vet._live_events(SOURCED, NOW, include_permanent=True)))
    assert vet._source_label({"source": "lesarts.com"}) == "lesarts.com"  # a record without its label: the key stands
    assert vet._source_label({"source": "lesarts.com", "metadata": {"source_label": "Palau de les Arts"}}) == "Palau de les Arts"


def test_the_upv_agenda_is_one_source_of_the_filter() -> None:
    """T-264: the seventeenth source appears by the label the ETL keeps for it, and its events answer the filter."""
    upv_events = [_event("Brilla con fuerza", 2, source="calum.upv.es/cultura", metadata={"source_label": "UPV · cultura y exposiciones"})]
    assert _pairs(vet._source_options(vet._live_events(SOURCED + upv_events, NOW))) == [("Todas las fuentes", "all"), ("IVAM (2)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example"), ("UPV · cultura y exposiciones (1)", "calum.upv.es/cultura")]
    layout = vet.render_valencia_events_tab()
    # One option per key: the label most of its records carry (one fixture record says "Ajuntament"). T-278: the tab opens on the
    # week, and «Fuente» counts what that week lists: seven of the fixture.
    assert _find(layout, vet.SOURCE_ID)["value"] == "all" and _options(layout, vet.SOURCE_ID) == [("Todas las fuentes", "all"), ("fixture (7)", "fixture")]


def test_fuente_keeps_the_events_of_one_source() -> None:
    assert _titles(vet.apply_filters(SOURCED, now=NOW, period="all", source="ivam.es")) == ["Taller", "Cine"]
    assert _titles(vet.apply_filters(SOURCED, now=NOW, period="all", source="larambleta.com")) == ["Concierto"]
    assert _titles(vet.apply_filters(SOURCED, now=NOW, period="all", source="nobody.example")) == []
    assert len(vet.apply_filters(SOURCED, now=NOW, period="all", source="all")) == 4
    # With the other filters, and with the offers shown (what began earlier needs "ongoing", as always).
    assert _titles(vet.apply_filters(SOURCED, now=NOW, period="all", source="ivam.es", include_permanent=True, include_ongoing=True)) == ["Taller", "Cine", "Museo permanente"]
    assert _titles(vet.apply_filters(SOURCED, now=NOW, period="today", source="ivam.es")) == []


def test_fuente_is_a_filter_the_controller_reads_and_limpiar_resets(sourced: dash.Dash) -> None:
    answer = _drive(sourced, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: "ivam.es"})

    assert _listed(_table(answer)) == ["Taller", "Cine", "Terminado"] and _count(answer) == "3 eventos · 0 gratis"  # T-278: "all" lists what is over, at the end
    assert _prop(answer, vet.SOURCE_ID, "value") is None  # the browser holds what the user chose
    cleared = _drive(sourced, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: "ivam.es"}, clicks={CLEAR: 1}, changed=f"{CLEAR}.n_clicks")
    assert _prop(cleared, vet.SOURCE_ID, "value") == "all" and _listed(_table(cleared)) == ["Concierto", "Taller", "Cine", "Sin etiqueta"]  # the week again
    # The preferences store sets the switch and the page size, never the source: the filter stands.
    restored = _drive(sourced, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: "ivam.es"}, prefs={"show_permanent": True, "per_page": 50, "n": 1}, changed=f"{vet.PREFS_ID}.data")
    assert _prop(restored, vet.SOURCE_ID, "value") is None and _listed(_table(restored)) == ["Taller", "Cine", "Terminado"]  # within "all", the offer began 40 days ago: not in the window without "ongoing"
    assert ("IVAM (3)", "ivam.es") in _pairs(_prop(restored, vet.SOURCE_ID, "options"))  # Taller, Cine and what is over: the count is what choosing the source lists
    assert _prop(restored, vet.PER_PAGE_ID, "value") == 50


def test_the_options_of_fuente_follow_the_switch(sourced: dash.Dash) -> None:
    """T-219: the offers count when they are shown. T-278: only when the range lists them, which for an offer that began a month ago takes «ongoing»."""
    shown = _drive(sourced, controls={vet.ONGOING_ID: ["ongoing"]}, show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert ("IVAM (3)", "ivam.es") in _pairs(_prop(shown, vet.SOURCE_ID, "options")) and _count(shown) == "5 eventos · 0 gratis"
    hidden = _drive(sourced, controls={vet.ONGOING_ID: ["ongoing"]}, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert ("IVAM (2)", "ivam.es") in _pairs(_prop(hidden, vet.SOURCE_ID, "options")) and ("IVAM (3)", "ivam.es") not in _pairs(_prop(hidden, vet.SOURCE_ID, "options"))
    # Without «ongoing» the offer is in no week: the switch moves nothing in «Fuente».
    offers_hidden = _drive(sourced, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert ("IVAM (2)", "ivam.es") in _pairs(_prop(offers_hidden, vet.SOURCE_ID, "options")) and _count(offers_hidden) == "4 eventos · 0 gratis"
    # The switch of «ongoing» alone moves the range too: the offer counts when it is switched on, and leaves when it is switched off.
    switched_on = _drive(sourced, controls={vet.ONGOING_ID: ["ongoing"]}, show_permanent=True, changed=f"{vet.ONGOING_ID}.value")
    assert _sources(switched_on) == [("Todas las fuentes", "all"), ("IVAM (3)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")] and _listed(_table(switched_on)) == ["Concierto", "Taller", "Cine", "Sin etiqueta", "Museo permanente"]
    switched_off = _drive(sourced, show_permanent=True, changed=f"{vet.ONGOING_ID}.value")
    assert _sources(switched_off) == [("Todas las fuentes", "all"), ("IVAM (2)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")] and _listed(_table(switched_off)) == ["Concierto", "Taller", "Cine", "Sin etiqueta"]


def test_a_source_that_only_the_ongoing_switch_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    """T-278: the switch of «ongoing» moves the range too: a museum whose exhibition began three weeks ago is offered while the switch is on
    and dropped with the choice when it goes off."""
    events = [_event("Exposición", -20, last_day=10, source="museo.example", category="arte", metadata={"source_label": "Museo de prueba"}), _event("Taller", 1, source="ivam.es", metadata={"source_label": "IVAM"})]
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in events])
    app = _app()
    on = _drive(app, controls={vet.ONGOING_ID: ["ongoing"], vet.SOURCE_ID: "museo.example"}, changed=f"{vet.ONGOING_ID}.value")
    assert _sources(on) == [("Todas las fuentes", "all"), ("IVAM (1)", "ivam.es"), ("Museo de prueba (1)", "museo.example")] and _listed(_table(on)) == ["Exposición"]
    off = _drive(app, controls={vet.ONGOING_ID: [], vet.SOURCE_ID: "museo.example"}, changed=f"{vet.ONGOING_ID}.value")
    assert _sources(off) == [("Todas las fuentes", "all"), ("IVAM (1)", "ivam.es")] and _prop(off, vet.SOURCE_ID, "value") == "all" and _listed(_table(off)) == ["Taller"]
    assert _pairs(vet._source_options_of_range(events, now=NOW, period="week7", include_ongoing=True)) == [("Todas las fuentes", "all"), ("IVAM (1)", "ivam.es"), ("Museo de prueba (1)", "museo.example")]


# --- T-278: «Fuente» follows the date range; «Todas las fechas» lists what is over --------------------------------------


UPV_SOURCE = "calum.upv.es/cultura"
# Two events of the UPV that ended a fortnight ago, as its agenda had them on 2026-12-01.
UPV_ENDED = [
    _event("Brilla con fuerza", -16, last_day=-14, source=UPV_SOURCE, category="arte", metadata={"source_label": "UPV · cultura y exposiciones"}),
    _event("Concierto de la coral", -20, last_day=-18, source=UPV_SOURCE, category="arte", metadata={"source_label": "UPV · cultura y exposiciones"}),
]


@pytest.fixture
def with_upv(monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
    """The sources fixture with the two events of the UPV that are over."""
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in SOURCED + UPV_ENDED])
    return _app()


def _sources(answer: dict) -> list[tuple[str, object]] | None:
    options = _prop(answer, vet.SOURCE_ID, "options")  # None: the callback left the select as it was
    return None if options is None else _pairs(options)


def test_todas_las_fechas_lists_what_is_over_at_the_end() -> None:
    """T-278: what is over is never listed, except under «Todas las fechas», after everything still on, the latest first, marked «finalizado»."""
    assert T["K"] in {event["title"] for event in vet.apply_filters(EVENTS, now=NOW, period="all", include_past=True)}
    assert T["K"] not in {event["title"] for event in vet.apply_filters(EVENTS, now=NOW, period="week7", include_past=True)}  # the other periods keep to what is still on
    assert T["K"] in {event["title"] for event in vet.apply_filters(EVENTS, now=NOW, period="custom", date_from="2026-11-01", date_to="2026-11-30", include_past=True)}  # inside a closed range, what is over is listed like any other when asked
    assert T["K"] not in {event["title"] for event in vet.apply_filters(EVENTS, now=NOW, period="custom", date_from="2026-12-01", date_to="2026-12-20", include_past=True)}  # a closed range keeps its first day: only "all" is open at its start
    assert T["K"] not in {event["title"] for event in vet.apply_filters(EVENTS, now=NOW, period="all", include_past=True, new_only=True, last_visit=NOW - timedelta(hours=1))}  # what is over is never new

    def ordered(period: str, sort_by: str = "start") -> list[str]:
        return _titles(vet._ordered(EVENTS, now=NOW, controls={**vet.DEFAULT_CONTROLS, vet.PERIOD_ID: period, vet.SORT_ID: sort_by}, last_visit=None))

    assert ordered("all") == _names("BALEJGCFHIK") and ordered("all", "start_desc") == _names("HFCGJELABIK")  # what is over is last, the latest first, whatever the order
    assert ordered("week7") == _names("BALEJGC") and ordered("today") == _names("BAL")
    two = [_event("Más antiguo", -30), _event("Menos antiguo", -3), _event("Sin fecha", None), _event("Mañana", 1)]
    assert _titles(vet.sort_events(two, "start", first_day=TODAY, now=NOW)) == ["Mañana", "Sin fecha", "Menos antiguo", "Más antiguo"]
    assert " · finalizado" in _texts(vet._when_cell(EVENTS[10], NOW)) and "finalizado" not in _texts(vet._when_cell(EVENTS[0], NOW)) and "finalizado" not in _texts(vet._when_cell(EVENTS[12], NOW))
    # The calendar and the export keep to what is still on: a day of the past holds nothing.
    month = vet.month_events(EVENTS, now=NOW, month=TODAY.replace(day=1), controls=vet.DEFAULT_CONTROLS, last_visit=None)
    assert all(T["K"] not in _titles(events) for events in month.values())
    exported = {item["title"] for item in vet._build_ics_payload(vet._exportable_upcoming_events(EVENTS, NOW))}
    assert T["B"] in exported and T["K"] not in exported


def test_fuente_offers_the_sources_of_the_date_range(with_upv: dash.Dash) -> None:
    """T-278, the decision: the options and the count of each come from the events the current date range lists; under «Todas las fechas»
    every source with events, current or past, appears."""
    week = _drive(with_upv)  # the default week, woken by the period: nothing of the UPV is still on
    assert _sources(week) == [("Todas las fuentes", "all"), ("IVAM (2)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")] and "UPV" not in _texts(_table(week))
    assert _pairs(vet._source_options_of_range(SOURCED + UPV_ENDED, now=NOW, period="week7")) == _sources(week)
    everything = _drive(with_upv, controls={vet.PERIOD_ID: "all"})
    assert _sources(everything) == [("Todas las fuentes", "all"), ("IVAM (3)", "ivam.es"), ("UPV · cultura y exposiciones (2)", UPV_SOURCE), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")]
    assert _count(everything) == "7 eventos · 0 gratis" and "finalizado" in _texts(_table(everything))
    today = _drive(with_upv, controls={vet.PERIOD_ID: "today"})
    assert _sources(today) == [("Todas las fuentes", "all"), ("La Rambleta (1)", "larambleta.com")]
    # The range and its two switches: the offer counts when it is listed; no other filter narrows the options.
    both = _drive(with_upv, controls={vet.PERIOD_ID: "all", vet.ONGOING_ID: ["ongoing"], vet.CATEGORY_ID: "cine"}, show_permanent=True)
    assert _sources(both) == [("Todas las fuentes", "all"), ("IVAM (4)", "ivam.es"), ("UPV · cultura y exposiciones (2)", UPV_SOURCE), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")]
    # A category change alone rebuilds nothing of «Fuente».
    assert _sources(_drive(with_upv, controls={vet.PERIOD_ID: "all", vet.CATEGORY_ID: "cine"}, changed=f"{vet.CATEGORY_ID}.value")) is None


def test_a_source_the_range_no_longer_lists_leaves_the_filter(with_upv: dash.Dash) -> None:
    """T-278: the UPV chosen under «Todas las fechas» lists its two events; a range without them drops the choice with the option, so the
    list never answers a source the select cannot show."""
    chosen = _drive(with_upv, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: UPV_SOURCE})
    assert _listed(_table(chosen)) == ["Brilla con fuerza", "Concierto de la coral"] and _count(chosen) == "2 eventos · 0 gratis"
    assert _prop(chosen, vet.SOURCE_ID, "value") is None  # the choice stands: the browser holds it
    narrower = _drive(with_upv, controls={vet.PERIOD_ID: "today", vet.SOURCE_ID: UPV_SOURCE})
    assert _prop(narrower, vet.SOURCE_ID, "value") == "all" and _sources(narrower) == [("Todas las fuentes", "all"), ("La Rambleta (1)", "larambleta.com")]
    assert _listed(_table(narrower)) == ["Concierto"] and _count(narrower) == "1 evento · 0 gratis"
    # A source the range still lists keeps the filter.
    kept = _drive(with_upv, controls={vet.PERIOD_ID: "today", vet.SOURCE_ID: "larambleta.com"})
    assert _prop(kept, vet.SOURCE_ID, "value") is None and _listed(_table(kept)) == ["Concierto"]
    # The day of the calendar is a range too; «Limpiar filtros» and the remembered switch rebuild the options of the range they leave.
    picked = _drive(with_upv, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: UPV_SOURCE}, picked="2026-11-28", changed=f"{vet.DAY_STORE_ID}.data")
    assert _prop(picked, vet.SOURCE_ID, "value") == "all" and _sources(picked) == [("Todas las fuentes", "all"), ("La Rambleta (1)", "larambleta.com")] and _listed(_table(picked)) == ["Concierto"]
    cleared = _drive(with_upv, controls={vet.PERIOD_ID: "all", vet.SOURCE_ID: "ivam.es"}, clicks={CLEAR: 1}, changed=f"{CLEAR}.n_clicks")
    assert _prop(cleared, vet.SOURCE_ID, "value") == "all" and _sources(cleared) == [("Todas las fuentes", "all"), ("IVAM (2)", "ivam.es"), ("La Rambleta (1)", "larambleta.com"), ("otro.example (1)", "otro.example")]  # the week again
    restored = _drive(with_upv, controls={vet.PERIOD_ID: "all"}, prefs={"show_permanent": True, "n": 1}, changed=f"{vet.PREFS_ID}.data")
    assert ("UPV · cultura y exposiciones (2)", UPV_SOURCE) in _sources(restored) and ("IVAM (3)", "ivam.es") in _sources(restored)


def test_a_term_matches_without_accents_and_every_word_must_appear() -> None:
    found = lambda term: _titles(vet.apply_filters(EVENTS, now=NOW, period="all", term=term))  # noqa: E731

    assert found("musica") == _names("AL")  # the category
    assert found("MÚSICA ruzafa") == [T["A"]]  # every word, accents and case apart
    assert found("ruzafa") == _names("AG")  # the zone: the venue spells it "Russafa"
    assert found("russafa") == [T["A"]]
    assert found("ninos") == [T["J"]]  # the description
    assert found("taller gratis") == [T["B"]]
    assert found("fires") == [T["C"]]  # the address
    assert found("ajuntament") == [T["E"]]  # the label of the source
    assert found("zzz") == [] and found("taller zz") == []
    assert found("  ") == _titles(vet.apply_filters(EVENTS, now=NOW, period="all"))  # blanks are no term


def test_the_search_covers_the_tags_and_the_source() -> None:
    events = [_event("Charla", 1, category="tech", tags=["python", "meetup"], source="meetup_tech"), _event("Otro", 1, tags=["cine"], address="C/ Mayor, 1")]

    assert _titles(vet.apply_filters(events, now=NOW, period="all", term="meetup")) == ["Charla"]
    assert _titles(vet.apply_filters(events, now=NOW, period="all", term="mayor")) == ["Otro"]
    assert _titles(vet.apply_filters(events, now=NOW, period="all", term="python")) == ["Charla"]


# --- "new since your last visit" ----------------------------------------------------------------------


def test_new_since_keeps_what_was_detected_after_the_previous_visit_and_is_still_on() -> None:
    previous = NOW - timedelta(hours=3)
    events = EVENTS + [_event("Lo de ayer, visto hoy", -1, hour="20:00", detected=1)]

    assert _titles(vet.new_since(events, previous, NOW)) == _names("CEG")
    assert vet.new_since(events, None, NOW) == []  # a first visit: nothing to compare with
    assert vet.new_since(events, NOW, NOW) == []  # everything was seen
    assert _under(new_only=True, last_visit=previous) == set(_names("CEG"))
    # The dates still apply on top of it.
    assert set(_titles(vet.apply_filters(EVENTS, now=NOW, period="weekend", new_only=True, last_visit=previous))) == {T["E"]}
    assert vet.apply_filters(EVENTS, now=NOW, new_only=True, last_visit=None) == []  # nothing "new" on a first visit


def test_the_notice_lists_the_new_events_and_its_button_names_the_rest() -> None:
    notice, label = vet.build_new_notice(EVENTS, NOW - timedelta(hours=3), NOW)

    assert label == "Ver los 3 nuevos en la tabla"
    assert _flat(notice[0]) == ["🆕 ", "Nuevos desde tu última visita: 3 eventos"]
    assert [_plain(item) for item in _props(notice[1])["children"]] == [
        "Feria Horeq · mar 01/12/2026 – 02/12/2026 · Feria Valencia",
        "Visita al Mercado Central · dom 29/11/2026 · 10:00 · Mercado Central · Gratis",
        "Meetup de Python · lun 30/11/2026 · 19:00 · Cowork Ruzafa · Gratis",
    ]
    second = _props(_props(notice[1])["children"][1])["children"][0]  # the title is a link to the event
    assert second.to_plotly_json()["type"] == "A" and _props(second)["href"] == f"https://example.invalid/{T['E'].lower().replace(' ', '-')}"
    # One event reads in the singular.
    notice, label = vet.build_new_notice(EVENTS, NOW - timedelta(minutes=15), NOW)  # only G (detected at NOW)
    assert label == "Ver el nuevo en la tabla" and _flat(notice[0])[-1] == "Nuevos desde tu última visita: 1 evento"


def test_the_notice_is_capped_and_says_how_many_more() -> None:
    dozen = [_event(f"Nuevo {index}", 3, detected=1) for index in range(12)]
    notice, label = vet.build_new_notice(dozen, NOW - timedelta(hours=2), NOW)

    assert label == "Ver los 12 nuevos en la tabla"
    assert [_plain(item) for item in _props(notice[1])["children"]] == [f"Nuevo {index} · mar 01/12/2026" for index in range(8)]
    assert _flat(notice[2]) == ["… y 4 más"]


def test_no_notice_without_a_previous_visit_or_without_something_new() -> None:
    assert vet.build_new_notice(EVENTS, None, NOW) == ("", "")
    assert vet.build_new_notice(EVENTS, NOW, NOW) == ("", "")
    assert vet.build_new_notice([], NOW - timedelta(hours=1), NOW) == ("", "")


# --- «Hoy en València», the strip at the top (T-219) ----------------------------------------------------


def test_the_daily_summary_counts_what_starts_today_and_this_week_by_category() -> None:
    summary = vet.daily_summary(EVENTS, now=NOW)

    assert _titles(summary["today"]) == _names("BAL")  # by the clock: 12:00, 20:00, 23:00; what began earlier is not in it
    assert summary["today_by_category"] == [("música", 2), ("infantil", 1)]
    assert _titles(summary["week"]) == _names("ABCEGJL")
    assert summary["week_by_category"] == [("infantil", 2), ("música", 2), ("ferias", 1), ("tech", 1), ("visitas y rutas", 1)]
    assert _titles(summary["new"]) == _names("CEG")  # detected less than a day ago: 1 h, half an hour, now; F was detected exactly 24 h ago
    assert vet.daily_summary([], now=NOW) == {"today": [], "week": [], "new": [], "today_by_category": [], "week_by_category": []}
    # A permanent offer counts only when the offers are shown.
    offers = EVENTS + [_event("Museo todo el año", 1, is_permanent=True)]
    assert _titles(vet.daily_summary(offers, now=NOW)["week"]) == _names("ABCEGJL")
    assert _titles(vet.daily_summary(offers, now=NOW, include_permanent=True)["week"]) == _names("ABCEGJL") + ["Museo todo el año"]


def _figures(node) -> list[str]:
    """The two counts of the strip, mark-up apart: ``3 eventos hoy``."""
    return [_plain(props) for props in _walk(node) if props.get("className") == "valencia-figure"]


def _strip(node) -> list[str]:
    """The lines of the strip's list, mark-up apart."""
    listed = next(props for props in _walk(node) if isinstance(props.get("className"), str) and props["className"].startswith("valencia-today-list"))
    return [_plain(_props(item)["children"]) for item in listed["children"]]  # a Dash component indexes by id: its props through to_plotly_json


def test_the_strip_says_what_is_on_today_and_this_week_and_lists_todays_events() -> None:
    layout = vet.render_valencia_events_tab()
    strip = _find(layout, vet.STRIP_ID)["children"]
    texts = _texts(strip)

    for text in ("3 nuevos desde ayer", "música 2", "infantil 1", "ferias 1", "tech 1", "visitas y rutas 1"):
        assert text in texts, text
    assert _figures(strip) == ["3 eventos hoy", "7 en los próximos 7 días"]
    assert _strip(strip) == [
        "12:00 · Taller de cerámica · Centre del Carme · Gratis",
        "20:00 · Concierto en Ruzafa · Sala Russafa · 12,5 €",
        "23:00 · Noche larga · Sala Midnight",
    ]
    assert "NUEVO" not in texts  # nothing today was detected in the last day
    # The header names the day and has the button that shows today in the table.
    header = _find(layout, vet.TODAY_ID)
    assert header is not None and "Hoy en València" in _texts(layout) and "sábado 28/11/2026" in _texts(layout)
    assert vet.STRIP_ID in _ids(layout)[: _ids(layout).index(vet.STATS_ID)]  # above the cards


def test_the_strip_marks_what_was_detected_in_the_last_day() -> None:
    events = [_event("Viejo", 0, detected=30), _event("Nuevo", 0, hour="18:00", detected=3, venue="Sala Nova", price=0), _event("Mañana", 1, detected=2)]
    body = vet.today_body(vet.daily_summary(events, now=NOW), now=NOW)

    assert _strip(body) == ["todo el día · Viejo", "18:00 · NUEVO · Nuevo · Sala Nova · Gratis"]
    assert "2 nuevos desde ayer" in _texts(body)  # Nuevo, and Mañana: what is new counts the whole week, the badge marks the lines
    # Nothing today: the list falls back to what starts next, with its day.
    later = vet.today_body(vet.daily_summary([_event("Pasado", -3, detected=40), _event("Pronto", 2, hour="19:00", detected=1)], now=NOW), now=NOW)
    assert _figures(later) == ["0 eventos hoy", "1 en los próximos 7 días"]
    assert _strip(later) == ["lun 30/11/2026 · 19:00 · NUEVO · Pronto"] and "1 nuevo desde ayer" in _texts(later)
    # At most five lines, then how many more.
    many = vet.today_body(vet.daily_summary([_event(f"Hoy {index}", 0, detected=100) for index in range(8)], now=NOW), now=NOW)
    assert len(_strip(many)) == 6 and _strip(many)[-1] == "… y 3 más" and "ninguno nuevo desde ayer" in _texts(many)


def test_the_strip_follows_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The offers follow the switch everywhere in the tab: the strip too, in the same call."""
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in EVENTS + [_event("Museo todo el año", 1, is_permanent=True)]])
    app = _app()
    hidden = _drive(app, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert "Museo todo el año" not in _texts(_prop(hidden, vet.STRIP_ID, "children")) and _figures(_prop(hidden, vet.STRIP_ID, "children"))[1] == "7 en los próximos 7 días"
    shown = _drive(app, show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert _figures(_prop(shown, vet.STRIP_ID, "children"))[1] == "8 en los próximos 7 días"  # counted; the list is the day's
    # A filter change leaves the strip alone: it depends on the day and the switch, not on the filters.
    assert vet.STRIP_ID not in _drive(app, controls={vet.PERIOD_ID: "today"})


def test_ver_hoy_shows_today_in_the_table_and_clears_the_filters(paged: dash.Dash) -> None:
    answer = _drive(paged, controls={vet.SOURCE_ID: "nobody", vet.SEARCH_ID: "zzz", vet.ONGOING_ID: ["ongoing"]}, clicks={VIEW_TODAY: 1}, changed=f"{VIEW_TODAY}.n_clicks")

    assert _listed(_table(answer)) == _names("BAL")
    assert {key: _prop(answer, key, "value") for key in FILTERS} == {key: vet.TODAY_VIEW_CONTROLS[key] for key in FILTERS}
    assert answer[vet.SEARCH_ID] == {"value": ""} and answer[vet.PAGE_STORE_ID] == {"data": 1}
    assert vet.SHOW_PERMANENT_ID not in answer  # the switch is a preference: "Ver hoy" leaves it


# --- «Calendario», the month view (T-219) -------------------------------------------------------------------------------

NOVEMBER = date(2026, 11, 1)
GRID = vet.month_days(NOVEMBER)
ON_THE_GRID = {  # what is on each day of the grid of November 2026 among EVENTS: what starts that day by the clock, then the festival that began on Thursday the 26th
    "2026-11-26": "M",
    "2026-11-27": "M",
    "2026-11-28": "BALM",
    "2026-11-29": "EJM",
    "2026-11-30": "GM",
    "2026-12-01": "C",
    "2026-12-02": "C",
}


def _cells(grid) -> list[dict]:
    """The props of the 42 day cells of a grid, in order."""
    return [props for props in _walk(grid) if isinstance(props.get("className"), str) and props["className"].startswith("valencia-cal-day")]


def _as_props(node) -> dict:
    """The props of one child met inside a tree, rendered by Dash or serialized in an answer."""
    return _props(node) if hasattr(node, "to_plotly_json") else node["props"]


def _titles_of(cell: dict) -> list[str]:
    """The lines a day lists, its «+N más» included, mark-up apart."""
    block = next((props for props in _walk(cell) if props.get("className") == "valencia-cal-titles"), None)
    return [_plain(_as_props(child)) for child in block["children"]] if block else []


def _dots(cell: dict) -> list[str]:
    """The colour classes of the dots of a day (what it shows below 768 px)."""
    block = next((props for props in _walk(cell) if props.get("className") == "valencia-cal-dots"), None)
    return [props["className"].split()[-1] for props in _walk(block) if str(props.get("className", "")).startswith("valencia-cal-dot ")] if block else []


def _events_of(cell: dict) -> int:
    """How many events a day has, as its label says ("sábado 28 de noviembre: 4 eventos")."""
    return int(cell["title"].rsplit(": ", 1)[1].split()[0])


def test_an_event_is_on_every_day_of_its_span_and_a_night_on_one() -> None:
    assert vet.span_days(EVENTS[0]) == (TODAY, TODAY)  # a concert tonight
    assert vet.span_days(EVENTS[2]) == (TODAY + timedelta(days=3), TODAY + timedelta(days=4))  # the fair, two days
    assert vet.span_days(EVENTS[11]) == (TODAY, TODAY)  # the night that ends tomorrow at four: still one day
    assert vet.span_days(EVENTS[3]) == (TODAY - timedelta(days=30), TODAY + timedelta(days=60))  # the exhibition that runs all season
    assert vet.span_days(EVENTS[8]) is None  # without a date


def test_the_grid_starts_on_the_monday_of_the_week_of_the_first_day() -> None:
    assert len(GRID) == 42 and GRID[0] == date(2026, 10, 26) and GRID[-1] == date(2026, 12, 6)  # the 1st of November 2026 is a Sunday
    assert GRID[35:37] == [date(2026, 11, 30), date(2026, 12, 1)]  # 35 days of November before the days of December
    assert vet.month_days(date(2026, 6, 1))[0] == date(2026, 6, 1)  # a Monday: no day of May
    assert vet.shift_month(date(2026, 12, 1), 1) == date(2027, 1, 1) and vet.shift_month(date(2027, 1, 1), -1) == date(2026, 12, 1) and vet.shift_month(date(2026, 11, 1), 14) == date(2028, 1, 1)
    assert vet.parse_month("2026-11") == date(2026, 11, 1)
    for value in (None, "", "2026", "2026-13", "2026-00", "abc-def", "2026-11-05", "2026-1x", [], 202611):
        assert vet.parse_month(value) is None, value


def test_the_days_follow_the_filters_that_are_not_dates_and_the_switch() -> None:
    on_day = vet.month_events(EVENTS, now=NOW, month=NOVEMBER, controls=vet.DEFAULT_CONTROLS, last_visit=None)

    assert {day.isoformat(): _titles(on_day[day]) for day in sorted(on_day)} == {day: _names(keys) for day, keys in ON_THE_GRID.items()}  # what is over (the 27th evening) is on no day
    # The category narrows the days; the period of the list does not touch them.
    music = vet.month_events(EVENTS, now=NOW, month=NOVEMBER, controls={**vet.DEFAULT_CONTROLS, vet.CATEGORY_ID: "música", vet.PERIOD_ID: "today"}, last_visit=None)
    assert [day.isoformat() for day in music] == ["2026-11-28"] and _titles(music[TODAY]) == _names("AL")
    # The permanent offers follow the switch: on every day of their span when they are shown, on none otherwise.
    shown = vet.month_events(EVENTS, now=NOW, month=NOVEMBER, controls=vet.DEFAULT_CONTROLS, last_visit=None, include_permanent=True)
    assert set(shown) == set(GRID[3:]) and T["D"] not in _titles(on_day[TODAY]) and T["D"] in _titles(shown[TODAY])  # the offer began on the 29th of October
    assert vet.month_events([], now=NOW, month=NOVEMBER, controls=vet.DEFAULT_CONTROLS, last_visit=None) == {}
    # Among what began earlier, the one closing first comes first, as in the table.
    fairs = [_event("Muestra larga", -10, last_day=20), _event("Muestra corta", -5, last_day=1), _event("Concierto", 0, hour="19:00")]
    assert _titles(vet.month_events(fairs, now=NOW, month=NOVEMBER, controls=vet.DEFAULT_CONTROLS, last_visit=None)[TODAY]) == ["Concierto", "Muestra corta", "Muestra larga"]


def test_the_grid_marks_today_and_the_day_chosen_and_lists_the_titles() -> None:
    chosen = {**vet.DEFAULT_CONTROLS, vet.PERIOD_ID: "custom", vet.FROM_ID: "2026-11-28", vet.TO_ID: "2026-11-28"}
    grid = vet.calendar(EVENTS, month=NOVEMBER, now=NOW, controls=chosen, last_visit=None)
    cells = _cells(grid)

    assert [_flat(_props(head))[0] for head in _props(grid)["children"][:7]] == list(WEEKDAYS)  # Monday first
    assert [_plain(cell["children"][0]) for cell in cells] == [str(day.day) for day in GRID]
    assert [("data-day" in cell) == (day.month == 11) for day, cell in zip(GRID, cells, strict=True)]  # the days of the neighbouring months are shown, not buttons
    assert cells[6]["data-day"] == "2026-11-01" and "id" not in cells[6]  # the day travels as data-day: valencia_state.js hands it to the store
    today = cells[GRID.index(TODAY)]
    assert " valencia-cal-today" in today["className"] and " valencia-cal-selected" in today["className"]
    assert [cell["className"] for cell in cells].count(today["className"]) == 1  # today is one day, and it is the one chosen
    assert _titles_of(today) == ["12:00 Taller de cerámica", "20:00 Concierto en Ruzafa", "23:00 Noche larga", "+1 más"]  # what starts today by the clock, three titles at most: the festival waits
    assert _dots(today) == ["bg-success", "bg-success", "bg-warning"] and _flat(next(props for props in _walk(today) if props.get("className") == "valencia-cal-count")) == ["4"]  # two of music, the others by name
    assert today["title"] == "sábado 28 de noviembre: 4 eventos" and today["aria-label"] == today["title"]
    assert _titles_of(cells[GRID.index(date(2026, 11, 29))]) == ["10:00 Visita al Mercado Central", "17:00 El dragón", "Festival de luz"]
    assert _titles_of(cells[GRID.index(date(2026, 11, 26))]) == ["Festival de luz"] and _titles_of(cells[GRID.index(date(2026, 11, 27))]) == ["Festival de luz"]  # one event, nothing more to say
    empty = cells[GRID.index(date(2026, 11, 7))]
    assert _titles_of(empty) == [] and _dots(empty) == [] and empty["title"] == "sábado 7 de noviembre: 0 eventos"
    assert "valencia-cal-today" not in cells[0]["className"] and "valencia-cal-out" in cells[0]["className"]


def test_the_calendar_view_shows_the_month_next_to_the_list() -> None:
    app = _app()
    answer = _drive(app, view=vet.CALENDAR_VIEW, changed=f"{vet.VIEW_ID}.value")

    assert _prop(answer, vet.CAL_COL_ID, "className") == vet.CAL_COL_CLASSES and _prop(answer, vet.RESULTS_COL_ID, "className") == vet.RESULTS_COL_CLASSES  # both columns, the calendar on the left from 992 px
    assert "col-12" in vet.CAL_COL_CLASSES and "col-12" in vet.RESULTS_COL_CLASSES and "d-none" not in vet.CAL_COL_CLASSES  # stacked below, never without a width
    assert _prop(answer, vet.CAL_LABEL_ID, "children") == "noviembre 2026" and vet.CAL_MONTH_ID not in answer  # the current month, nothing to remember yet
    cells = _cells(_prop(answer, vet.CAL_GRID_ID, "children"))
    assert len(cells) == 42 and _titles_of(cells[GRID.index(date(2026, 11, 30))]) == ["19:00 Meetup de Python", "Festival de luz"]  # what starts that day, then the festival that runs to it
    assert _listed(_table(answer)) == _names("BALEJGC")  # the list is the one of the list view
    # Back to the list: the column of the calendar hides, the list takes the row, and the grid is left alone.
    back = _drive(app, changed=f"{vet.VIEW_ID}.value")
    assert _prop(back, vet.CAL_COL_ID, "className") == vet.CAL_COL_HIDDEN and _prop(back, vet.RESULTS_COL_ID, "className") == vet.RESULTS_COL_WIDE
    assert vet.CAL_GRID_ID not in back and vet.CAL_LABEL_ID not in back and vet.VIEW_ID not in back
    # The tab opens in the list view, with the calendar and its buttons in the page but hidden.
    layout = vet.render_valencia_events_tab()
    assert _find(layout, vet.CAL_COL_ID)["className"] == vet.CAL_COL_HIDDEN and _find(layout, vet.CAL_GRID_ID)["children"] is None
    assert _find(layout, vet.RESULTS_COL_ID)["className"] == vet.RESULTS_COL_WIDE
    ids = _ids(layout)
    assert ids.index(vet.CAL_COL_ID) < ids.index(vet.RESULTS_ID) < ids.index(vet.PAGER_ID)  # below 992 px the calendar stacks above the list
    assert ids.index(vet.VIEW_ID) < ids.index(vet.CAL_COL_ID)
    assert _options(layout, vet.VIEW_ID) == [("Lista", "list"), ("Calendario", "calendar"), ("Para ti", "for_you"), ("Mapa", "map")] and _find(layout, vet.VIEW_ID)["value"] == "list"
    assert {vet.CAL_PREV_ID, vet.CAL_TODAY_ID, vet.CAL_NEXT_ID, vet.CAL_MONTH_ID, vet.CAL_LABEL_ID, vet.RESULTS_COL_ID, vet.DAY_STORE_ID} <= set(ids)


def test_a_click_on_a_day_filters_the_list_to_that_day() -> None:
    # The click reaches the controller as valencia_state.js sends it: the store of the picked day, never the button itself.
    answer = _drive(_app(), view=vet.CALENDAR_VIEW, picked="2026-11-28", changed=f"{vet.DAY_STORE_ID}.data")

    assert _prop(answer, vet.PERIOD_ID, "value") == "custom" and _prop(answer, vet.FROM_ID, "value") == "2026-11-28" and _prop(answer, vet.TO_ID, "value") == "2026-11-28"
    assert _prop(answer, vet.ONGOING_ID, "value") == [vet.ONGOING_VALUE]  # what began earlier and is still on that day is in the list
    assert _prop(answer, vet.RANGE_ROW_ID, "hidden") is False and answer[vet.PAGE_STORE_ID] == {"data": 1}
    assert set(_listed(_table(answer))) == set(_names("BALM")) and _count(answer) == "4 eventos · 2 gratis"  # the festival is free too
    assert " valencia-cal-selected" in _cells(_prop(answer, vet.CAL_GRID_ID, "children"))[GRID.index(TODAY)]["className"]
    assert vet.CAL_MONTH_ID not in answer  # the day is in the month shown
    # The other filters stay as they are.
    kept = _drive(_app(), view=vet.CALENDAR_VIEW, controls={vet.CATEGORY_ID: "música"}, picked="2026-11-28", changed=f"{vet.DAY_STORE_ID}.data")
    assert _prop(kept, vet.CATEGORY_ID, "value") == "música" and set(_listed(_table(kept))) == set(_names("AL"))
    # A day the script hands over that is not of the month shown leaves the month alone; the store without a day changes nothing.
    other = _drive(_app(), view=vet.CALENDAR_VIEW, month="2026-11", picked="2027-01-15", changed=f"{vet.DAY_STORE_ID}.data")
    assert vet.CAL_MONTH_ID not in other and _prop(other, vet.CAL_LABEL_ID, "children") == "noviembre 2026"
    assert _drive(_app(), view=vet.CALENDAR_VIEW, changed=f"{vet.DAY_STORE_ID}.data") == {}
    assert _drive(_app(), view=vet.CALENDAR_VIEW, picked="no-es-un-dia", changed=f"{vet.DAY_STORE_ID}.data") == {}


def test_the_months_move_and_hoy_comes_back() -> None:
    app = _app()
    nxt = _drive(app, view=vet.CALENDAR_VIEW, clicks={CAL_NEXT: 1}, changed=f"{CAL_NEXT}.n_clicks")

    assert nxt[vet.CAL_MONTH_ID] == {"data": "2026-12"} and _prop(nxt, vet.CAL_LABEL_ID, "children") == "diciembre 2026"
    assert _titles_of(_cells(_prop(nxt, vet.CAL_GRID_ID, "children"))[1]) == ["Feria Horeq"]  # the first of December is the Tuesday of the first row
    assert _listed(_table(nxt)) == _names("BALEJGC") and _prop(nxt, vet.PAGE_STORE_ID, "data") == 1  # the list stays where it was
    back = _drive(app, view=vet.CALENDAR_VIEW, month="2026-12", clicks={CAL_PREV: 1}, changed=f"{CAL_PREV}.n_clicks")
    assert back[vet.CAL_MONTH_ID] == {"data": "2026-11"} and _prop(back, vet.CAL_LABEL_ID, "children") == "noviembre 2026"
    # «Hoy»: the current month again, and today in the list, as «Ver hoy».
    hoy = _drive(app, view=vet.CALENDAR_VIEW, month="2027-03", clicks={CAL_TODAY: 1}, changed=f"{CAL_TODAY}.n_clicks")
    assert hoy[vet.CAL_MONTH_ID] == {"data": "2026-11"} and _prop(hoy, vet.PERIOD_ID, "value") == "today" and _listed(_table(hoy)) == _names("BAL")
    ver_hoy = _drive(app, view=vet.CALENDAR_VIEW, month="2027-03", clicks={VIEW_TODAY: 1}, changed=f"{VIEW_TODAY}.n_clicks")
    assert ver_hoy[vet.CAL_MONTH_ID] == {"data": "2026-11"}
    # Until a button sets it, the month is that of a custom range, else the current one.
    ranged = _drive(app, view=vet.CALENDAR_VIEW, controls={vet.PERIOD_ID: "custom", vet.FROM_ID: "2027-01-15", vet.TO_ID: "2027-01-20"}, changed=f"{vet.FROM_ID}.value")
    assert _prop(ranged, vet.CAL_LABEL_ID, "children") == "enero 2027" and vet.CAL_MONTH_ID not in ranged
    stored = _drive(app, view=vet.CALENDAR_VIEW, month="2026-10", controls={vet.PERIOD_ID: "custom", vet.FROM_ID: "2027-01-15", vet.TO_ID: "2027-01-20"}, changed=f"{vet.FROM_ID}.value")
    assert _prop(stored, vet.CAL_LABEL_ID, "children") == "octubre 2026"  # the month the calendar was last set to wins
    # The buttons just rendered change nothing.
    assert _drive(app, view=vet.CALENDAR_VIEW, clicks={CAL_PREV: None}, changed=f"{CAL_PREV}.n_clicks") == {}


def test_the_calendar_follows_the_switch_and_the_view_is_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in EVENTS])  # EVENTS already holds the offer D, hidden by default
    app = _app()
    hidden = _cells(_prop(_drive(app, view=vet.CALENDAR_VIEW, changed=f"{vet.VIEW_ID}.value"), vet.CAL_GRID_ID, "children"))
    shown = _cells(_prop(_drive(app, view=vet.CALENDAR_VIEW, show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value"), vet.CAL_GRID_ID, "children"))

    assert T["D"] not in _texts(hidden) and T["D"] in _texts(shown[GRID.index(date(2026, 10, 29))])  # the offer began on the 29th of October
    # Shown, every day of November carries one event more: the offer is on the day even when the three titles do not name it.
    assert [_events_of(cell) for cell in shown if "title" in cell] == [_events_of(cell) + 1 for cell in hidden if "title" in cell]
    assert _titles_of(shown[GRID.index(TODAY)]) == ["12:00 Taller de cerámica", "20:00 Concierto en Ruzafa", "23:00 Noche larga", "+2 más"]  # the offer and the festival began earlier: after the three, counted
    # The view is a preference, restored in the call of the preferences store; the list view is the opening state and restores nothing.
    restored = _drive(app, prefs={"view": "calendar", "n": 1}, changed=f"{vet.PREFS_ID}.data")
    assert _prop(restored, vet.VIEW_ID, "value") == "calendar" and _prop(restored, vet.CAL_COL_ID, "className") == vet.CAL_COL_CLASSES and len(_cells(_prop(restored, vet.CAL_GRID_ID, "children"))) == 42
    assert _drive(app, prefs={"view": "list", "n": 1}, changed=f"{vet.PREFS_ID}.data") == {} and _drive(app, prefs={"view": "mapa", "n": 1}, changed=f"{vet.PREFS_ID}.data") == {}
    assert vet._remembered({"view": "calendar", "per_page": 50}) == {"per_page": 50, "view": "calendar"} and vet._remembered({"view": "list"}) == {}


# --- «Para ti» (T-219): the starred events and what starts in the chosen categories ---------------------------------------


def _hash_of(key: str) -> str:
    event = next(event for event in EVENTS if event["title"] == T[key])
    return saved_items.item_hash(event["url"], event["title"])


def _chips(answer: dict) -> dict[str, list[tuple[str, bool]]]:
    """``{group: [(value, on)]}`` of the chips of the panel, in order."""
    panel = _table(answer)
    groups: dict[str, list[tuple[str, bool]]] = {}
    for props in _walk(panel):
        if str(props.get("className", "")).startswith("valencia-pick-chip"):
            groups.setdefault(str(props["data-wt-pick"]), []).append((str(props["data-wt-value"]), " is-on" in props["className"]))
    return groups


def test_para_ti_shows_the_starred_events_and_what_starts_in_the_chosen_categories() -> None:
    music = {"categories": ["música"]}
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=music, saved=set())) == _names("AL")  # what starts within seven days, by date
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=music, saved={_hash_of("E")})) == _names("ALE")  # a starred event of another category, in its place by date
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=music, saved={_hash_of("K")})) == _names("AL")  # a starred event that is over is not shown
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=music, saved={_hash_of("D")})) == _names("ALD")  # a starred offer stays whatever the switch says
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice={"categories": ["otro"]}, saved={_hash_of("I")})) == _names("I")  # starred, without a date: last
    # Zones narrow the choice; an event without a zone matches no zone.
    kids = {"categories": ["infantil", "tech"]}
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=kids, saved=set())) == _names("BJG")
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice={**kids, "zones": ["Ruzafa"]}, saved=set())) == _names("G")
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice={"categories": ["música"], "zones": ["Ruzafa"]}, saved=set())) == _names("A")
    # Without a category nothing is chosen yet; the stars are listed all the same; the offers follow the switch for what is not starred.
    assert vet.for_you_events(EVENTS, now=NOW, choice=None, saved=set()) == [] and vet.for_you_events(EVENTS, now=NOW, choice={"zones": ["Ruzafa"]}, saved=set()) == []
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice=None, saved={_hash_of("E")})) == _names("E") and _titles(vet.for_you_events(EVENTS, now=NOW, choice=None, saved={_hash_of("D")})) == _names("D")
    assert _titles(vet.for_you_events(EVENTS, now=NOW, choice={"categories": ["arte"]}, saved=set(), include_permanent=True)) == _names("D")
    # The choice is read from what the browser hands over, and only when it holds a category.
    assert vet._remembered({"for_you": {"categories": ["música", "tech"], "zones": ["Ruzafa"], "n": 1}}) == {"for_you": {"categories": ["música", "tech"], "zones": ["Ruzafa"]}}
    assert vet._remembered({"for_you": {"categories": [], "zones": ["Ruzafa"]}}) == {} and vet._remembered({"for_you": "música"}) == {} and vet._remembered({"for_you": {"categories": ["música", 3]}}) == {"for_you": {"categories": ["música", "3"], "zones": []}}


def test_every_row_has_a_star_the_garden_script_flips() -> None:
    table = vet.build_events_table([EVENTS[0], EVENTS[1]])
    stars = [props for props in _walk(table) if str(props.get("data-kg-store", "")) == vet.SAVE_REQUEST_ID]

    assert [star["data-kg-hash"] for star in stars] == [_hash_of("A"), _hash_of("B")] and all(star["data-kg-saved"] == "0" and star["children"] == "☆" for star in stars)
    assert all("btn-outline-secondary" in star["className"] for star in stars) and "btn-warning" not in stars[0]["className"]
    assert [th["props"]["children"] for th in _typed(table) if th["type"] == "Th"] == ["", "Evento", "Cuándo", "Dónde", "Precio", "Categoría"]  # the star leads, unnamed
    assert set(saved_items.SAVE_CANDIDATES) == {_hash_of("A"), _hash_of("B")} and saved_items.SAVE_CANDIDATES[_hash_of("A")]["tab"] == "valencia"
    assert "Concierto en Ruzafa" == saved_items.SAVE_CANDIDATES[_hash_of("A")]["title"]
    # A saved event shows its filled star.
    saved_items.toggle_saved({**EVENTS[0], "tab": "valencia"})
    filled = [props for props in _walk(vet.build_events_table([EVENTS[0]])) if str(props.get("data-kg-store", "")) == vet.SAVE_REQUEST_ID][0]
    assert filled["data-kg-saved"] == "1" and filled["children"] == "★" and "btn-warning" in filled["className"]


def test_a_star_click_reaches_the_saved_file_and_the_script_gets_the_state_back() -> None:
    app = _app()
    assert saved_items.load_saved() == []

    first = call(app, find(app, f"{vet.SAVE_OUTCOME_ID}.children"), [entry(vet.SAVE_REQUEST_ID, "data", {"hash": _hash_of("A"), "n": 1})], [f"{vet.SAVE_REQUEST_ID}.data"])
    assert first == {vet.SAVE_OUTCOME_ID: {"children": f"1|{_hash_of('A')}|1"}}
    record = saved_items.load_saved()[0]
    assert record["hash"] == _hash_of("A") and record["tab"] == "valencia" and record["title"] == T["A"] and record["url"] == EVENTS[0]["url"] and record["source"] == "fixture"
    second = call(app, find(app, f"{vet.SAVE_OUTCOME_ID}.children"), [entry(vet.SAVE_REQUEST_ID, "data", {"hash": _hash_of("A"), "n": 2})], [f"{vet.SAVE_REQUEST_ID}.data"])
    assert second == {vet.SAVE_OUTCOME_ID: {"children": f"2|{_hash_of('A')}|0"}} and saved_items.load_saved() == []
    # A hash the page never showed toggles nothing; a request without a hash is not answered.
    assert call(app, find(app, f"{vet.SAVE_OUTCOME_ID}.children"), [entry(vet.SAVE_REQUEST_ID, "data", {"hash": "no-such-hash", "n": 3})], [f"{vet.SAVE_REQUEST_ID}.data"]) == {vet.SAVE_OUTCOME_ID: {"children": "3|no-such-hash|0"}}
    assert call(app, find(app, f"{vet.SAVE_OUTCOME_ID}.children"), [entry(vet.SAVE_REQUEST_ID, "data", {"n": 4})], [f"{vet.SAVE_REQUEST_ID}.data"]) == {}
    # The layout carries the store the script writes to, and the outcome the script reads.
    layout = vet.render_valencia_events_tab()
    assert vet.SAVE_REQUEST_ID in _ids(layout) and _find(layout, vet.SAVE_OUTCOME_ID)["className"] == "wt-save-outcome" and _find(layout, vet.SAVE_OUTCOME_ID)["hidden"] is True


def test_para_ti_asks_for_the_choice_until_one_is_made() -> None:
    app = _app()
    answer = _drive(app, view=vet.FOR_YOU_VIEW, changed=f"{vet.VIEW_ID}.value")

    text = _texts(_table(answer))
    assert "Para ti" in text and "Elige" in text and "próximos 7 días" in text and "estrella" in text
    chips = _chips(answer)
    assert [value for value, _ in chips["categories"]] == ["infantil", "música", "cine", "deporte", "ferias", "fiestas", "otro", "tech", "visitas y rutas"]  # every category still on, the most frequent first, without the hidden offer
    assert [value for value, _ in chips["zones"]] == ["Ciutat Vella", "Ruzafa", "Extramurs", "Paterna", "Pla del Real", "Quatre Carreres", vet.NO_ZONE] and "Ciutat Vella (2)" in text
    assert not any(on for group in chips.values() for _, on in group)
    assert "0 eventos" in _pager(answer) and "oferta permanente" not in text
    assert _options(vet.render_valencia_events_tab(), vet.VIEW_ID) == [("Lista", "list"), ("Calendario", "calendar"), ("Para ti", "for_you"), ("Mapa", "map")]  # the third view of the switch, before the map
    assert _prop(answer, vet.CAL_COL_ID, "className") == vet.CAL_COL_HIDDEN and _prop(answer, vet.RESULTS_COL_ID, "className") == vet.RESULTS_COL_WIDE


def test_para_ti_lists_the_stars_even_before_a_category_is_chosen() -> None:
    saved_items.toggle_saved({**EVENTS[4], "tab": "valencia"})  # E, starred from the list
    answer = _drive(_app(), view=vet.FOR_YOU_VIEW, changed=f"{vet.VIEW_ID}.value")

    assert "Elige" in _texts(_table(answer)) and _listed(_table(answer)) == _names("E") and _pager(answer) == "Mostrando 1–1 de 1 · Página 1 de 1"


def test_para_ti_lists_what_starts_in_the_chosen_categories_with_the_starred_events(paged: dash.Dash) -> None:
    saved_items.toggle_saved({**EVENTS[4], "tab": "valencia"})  # E, "visitas y rutas": starred
    prefs = {"view": "for_you", "for_you": {"categories": ["música"]}, "n": 1}
    answer = _drive(paged, prefs=prefs, changed=f"{vet.PREFS_ID}.data")

    assert _prop(answer, vet.VIEW_ID, "value") == "for_you" and _listed(_table(answer)) == _names("ALE")
    text = _texts(_table(answer))
    assert "Para ti" in text and "3 eventos" in text and "1 guardado" in text and "música" in text and "No sigue los filtros" in text
    assert [value for value, on in _chips(answer)["categories"] if on] == ["música"] and not any(on for _, on in _chips(answer)["zones"])
    assert _pager(answer) == "Mostrando 1–3 de 3 · Página 1 de 1" and answer[vet.PAGE_STORE_ID] == {"data": 1}
    # The choice stays with the view through the store, and the view ignores the filters of the list.
    later = _drive(paged, view=vet.FOR_YOU_VIEW, prefs=prefs, controls={vet.PERIOD_ID: "today", vet.CATEGORY_ID: "arte"}, changed=f"{vet.FROM_ID}.value")
    assert _listed(_table(later)) == _names("ALE") and vet.CATEGORY_ID not in later  # the filters stand as they are: the view ignores them
    # Unstarred from the file, the event leaves with the next render.
    saved_items.toggle_saved({**EVENTS[4], "tab": "valencia"})
    assert _listed(_table(_drive(paged, view=vet.FOR_YOU_VIEW, prefs=prefs, changed=f"{vet.VIEW_ID}.value"))) == _names("AL")
    # A zone choice narrows the view, and the chips say which are on.
    zoned = _drive(paged, view=vet.FOR_YOU_VIEW, prefs={**prefs, "for_you": {"categories": ["música"], "zones": ["Ruzafa"]}}, changed=f"{vet.VIEW_ID}.value")
    assert _listed(_table(zoned)) == _names("A") and ("Ruzafa", True) in _chips(zoned)["zones"] and ("Ciutat Vella", False) in _chips(zoned)["zones"]
    # Pages walk as in the list: the week's seven events and the thirty extras (day 5, "otro") in every category, 25 per page.
    every = {"categories": ["música", "infantil", "cine", "deporte", "ferias", "fiestas", "otro", "tech", "visitas y rutas"]}
    first = _drive(paged, view=vet.FOR_YOU_VIEW, prefs={**prefs, "for_you": every}, changed=f"{vet.VIEW_ID}.value")
    assert _listed(_table(first)) == _names("BALEJGC") + [f"Extra {index}" for index in range(18)] and _pager(first) == "Mostrando 1–25 de 37 · Página 1 de 2"
    second = _drive(paged, view=vet.FOR_YOU_VIEW, prefs={**prefs, "for_you": every}, page=1, clicks={NEXT: 1}, changed=f"{NEXT}.n_clicks")
    assert _listed(_table(second)) == [f"Extra {index}" for index in range(18, 30)] and _pager(second) == "Mostrando 26–37 de 37 · Página 2 de 2"
    # The offers follow the switch: with it on, the offer of a chosen category is on every day of the window.
    shown = _drive(paged, view=vet.FOR_YOU_VIEW, prefs=prefs, show_permanent=True, controls={vet.CATEGORY_ID: "arte"}, changed=f"{vet.VIEW_ID}.value")
    assert _listed(_table(shown)) == _names("AL")  # "arte" is a filter of the list, not of the view
    arte = _drive(paged, view=vet.FOR_YOU_VIEW, prefs={**prefs, "for_you": {"categories": ["arte", "música"]}}, show_permanent=True, changed=f"{vet.VIEW_ID}.value")
    assert _listed(_table(arte)) == _names("ALD")


def test_the_script_hands_the_chips_to_the_preferences_store() -> None:
    script = JS_PATH.read_text(encoding="utf-8")

    assert "for_you" in script and '"data-wt-pick"' in script and "data-wt-value" in script
    assert vet.SAVE_OUTCOME_ID in script and vet.FOR_YOU_VIEW in script  # a star answered in «Para ti» renders the view again


# --- «Mapa», the events on a map (T-219) -------------------------------------------------------------------------------


MAP_JS_PATH = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets" / "js" / "valencia_map.js"
MAP_CSS_PATH = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets" / "css" / "valencia_events.css"
# Where the ETL placed some of EVENTS (T-219): the coordinates of the record, and the basis it keeps in its metadata.
# "venue" and "address" are Nominatim's answer; "zone" is the centre of the zone, when nothing better was found, and
# the marker is drawn dashed. E, F, K and M name a place the ETL could not place: no coordinates, no marker. A and L
# share one place.
PLACED = {"A": (39.4625, -0.374, "venue"), "B": (39.4773, -0.3783, "venue"), "C": (39.5038, -0.4284, "address"), "D": (39.476, -0.375, "venue"), "G": (39.4701, -0.3722, "venue"), "J": (39.473, -0.386, "zone"), "L": (39.4625, -0.374, "venue")}


@pytest.fixture
def mapped(monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
    """The tab with the events as the ETL writes them since T-219: coordinates on the records it could place."""
    events = []
    for key, event in zip("ABCDEFGHIJKLM", EVENTS, strict=True):
        placed = PLACED.get(key)
        events.append(dict(event, lat=placed[0], lon=placed[1], metadata={**event.get("metadata", {}), "geo_basis": placed[2]}) if placed else dict(event))
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in events])
    return _app()


def _points(answer: dict) -> list[dict]:
    """The elements the map reads, as serialized: the props of each ``valencia-point``, in the order of the list."""
    return [props for props in _walk(_prop(answer, vet.MAP_POINTS_ID, "children")) if props.get("className") == "valencia-point"]


def _caption(answer: dict) -> str:
    return _texts(_prop(answer, vet.MAP_CAPTION_ID, "children"))


WEEK_LEGEND = " | música, fiestas y deporte | tech y charlas | infantil | ferias y gastronomía | aproximado"  # the legend of the week: a dot per colour on the map, the marks of its markers last


def test_the_map_view_puts_every_event_with_coordinates_on_a_map_above_the_list(mapped: dash.Dash) -> None:
    answer = _drive(mapped, view=vet.MAP_VIEW, changed=f"{vet.VIEW_ID}.value")

    assert _prop(answer, vet.MAP_COL_ID, "className") == vet.MAP_COL_CLASSES and "col-12" in vet.MAP_COL_CLASSES and "d-none" not in vet.MAP_COL_CLASSES  # the full width, above the list
    assert _prop(answer, vet.RESULTS_COL_ID, "className") == vet.RESULTS_COL_WIDE and _prop(answer, vet.CAL_COL_ID, "className") == vet.CAL_COL_HIDDEN
    assert vet.CAL_GRID_ID not in answer and vet.CAL_LABEL_ID not in answer  # the calendar is left alone
    points = _points(answer)
    assert [point["data-title"] for point in points] == _names("BALJGC")  # the order of the list
    carme = points[0]
    assert (carme["data-lat"], carme["data-lon"], carme["data-when"], carme["data-where"], carme["data-category"], carme["data-color"]) == ("39.477300", "-0.378300", "sáb 28/11/2026 · 12:00", "Centre del Carme", "infantil", "warning")
    assert carme["data-url"] == EVENTS[1]["url"] and carme["data-zone"] == "Ciutat Vella" and carme["data-free"] == "1"
    assert carme["data-basis"] == "venue" and "data-permanent" not in carme
    assert points[3]["data-basis"] == "zone"  # what only its zone placed is marked approximate
    assert (points[1]["data-lat"], points[1]["data-lon"]) == (points[2]["data-lat"], points[2]["data-lon"])  # two events at one place: valencia_map.js fans them out
    assert _caption(answer) == "6 eventos en el mapa · 1 aproximado (en el centro de su zona) · 1 sin coordenadas, solo en la lista" + WEEK_LEGEND
    assert _listed(_table(answer)) == _names("BALEJGC") and _count(answer) == "7 eventos · 3 gratis"  # below, the list of the list view
    # Back to the list: the column hides, the list takes the row, the points are left alone.
    back = _drive(mapped, changed=f"{vet.VIEW_ID}.value")
    assert _prop(back, vet.MAP_COL_ID, "className") == vet.MAP_COL_HIDDEN and _prop(back, vet.RESULTS_COL_ID, "className") == vet.RESULTS_COL_WIDE
    assert vet.MAP_POINTS_ID not in back and vet.MAP_CAPTION_ID not in back
    # The tab opens in the list view, the map column in the page but hidden, between the calendar and the list.
    layout = vet.render_valencia_events_tab()
    ids = _ids(layout)
    assert _find(layout, vet.MAP_COL_ID)["className"] == vet.MAP_COL_HIDDEN and _find(layout, vet.MAP_POINTS_ID)["children"] is None
    assert ids.index(vet.CAL_COL_ID) < ids.index(vet.MAP_COL_ID) < ids.index(vet.MAP_ID) < ids.index(vet.MAP_POINTS_ID) < ids.index(vet.RESULTS_ID) < ids.index(vet.PAGER_ID)
    assert _find(layout, vet.MAP_NOTICE_ID)["hidden"] is True and {vet.MAP_CAPTION_ID, vet.MAP_ID} <= set(_served_ids(mapped))  # a container Leaflet keeps: never re-created by a callback


def test_the_markers_follow_the_filters_and_the_switch(mapped: dash.Dash) -> None:
    music = _drive(mapped, view=vet.MAP_VIEW, controls={vet.CATEGORY_ID: "música"}, changed=f"{vet.CATEGORY_ID}.value")
    assert [point["data-title"] for point in _points(music)] == _names("AL") and _caption(music) == "2 eventos en el mapa | música, fiestas y deporte"
    running = {vet.ONGOING_ID: ["ongoing"]}
    hidden = _drive(mapped, view=vet.MAP_VIEW, controls=running, changed=f"{vet.ONGOING_ID}.value")
    shown = _drive(mapped, view=vet.MAP_VIEW, controls=running, show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert [point["data-title"] for point in _points(hidden)] == _names("BALJGC") and _caption(hidden) == "6 eventos en el mapa · 1 aproximado (en el centro de su zona) · 2 sin coordenadas, solo en la lista" + WEEK_LEGEND
    assert [point["data-title"] for point in _points(shown)] == _names("BALJGCD")  # the offer joins the map only while the switch is on
    offer = _points(shown)[-1]
    assert offer["data-permanent"] == "1" and offer["data-color"] == "secondary"
    assert _caption(shown) == "7 eventos en el mapa · 1 aproximado (en el centro de su zona) · 2 sin coordenadas, solo en la lista | música, fiestas y deporte | tech y charlas | infantil | ferias y gastronomía | otras categorías | aproximado | oferta permanente"
    # Nothing matches: no marker and no caption; the list below says how to widen.
    nothing = _drive(mapped, view=vet.MAP_VIEW, controls={vet.SEARCH_ID: "zzz"}, changed=f"{vet.SEARCH_ID}.value")
    assert _points(nothing) == [] and _caption(nothing) == "" and "Ningún evento con estos filtros" in _texts(_table(nothing))
    # A view the browser remembers comes back with its map.
    remembered = _drive(mapped, prefs={"view": vet.MAP_VIEW, "n": 1}, changed=f"{vet.PREFS_ID}.data")
    assert remembered[vet.VIEW_ID] == {"value": vet.MAP_VIEW} and _prop(remembered, vet.MAP_COL_ID, "className") == vet.MAP_COL_CLASSES
    assert [point["data-title"] for point in _points(remembered)] == _names("BALJGC")


def test_the_map_shows_every_page_and_says_what_it_could_not_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """A page of the list is not the map: every event that passes is a marker, and what has no coordinates is counted."""
    events = [dict(event, lat=39.47, lon=-0.37) for event in EVENTS + EXTRAS] + [_event("Sin lugar", 2)]
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in events])
    app = _app()
    answer = _drive(app, view=vet.MAP_VIEW, changed=f"{vet.VIEW_ID}.value")

    assert len(_rows(_table(answer))) == 25 and len(_points(answer)) == 37  # 38 in the week, the one without coordinates apart
    assert _caption(answer) == "37 eventos en el mapa · 1 sin coordenadas, solo en la lista | música, fiestas y deporte | tech y charlas | infantil | ferias y gastronomía | otras categorías"  # the legend names the colours on the map, their families in a fixed order
    alone = _drive(app, view=vet.MAP_VIEW, controls={vet.SEARCH_ID: "Sin lugar"}, changed=f"{vet.SEARCH_ID}.value")
    assert _points(alone) == [] and _caption(alone) == "Ninguno de estos eventos tiene coordenadas todavía: están todos en la lista de abajo."
    # A file written before the geocoding: nothing to put on the map, and the list complete.
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in EVENTS])
    old = _drive(app, view=vet.MAP_VIEW, changed=f"{vet.VIEW_ID}.value")
    assert _points(old) == [] and _caption(old) == "Ninguno de estos eventos tiene coordenadas todavía: están todos en la lista de abajo." and _listed(_table(old)) == _names("BALEJGC")


def test_a_point_says_where_and_when_and_how_exact_its_event_is() -> None:
    placed = dict(_event("En el mapa", 1, hour="19:00", venue="Sala Moon", address="Carrer de la Lluna, 3", zone="Ciutat Vella", price=0, metadata={"geo_basis": "address"}), lat=39.479, lon=-0.3735)
    approx = dict(_event("Aproximado", 2, zone="Ruzafa", metadata={"geo_basis": "zone"}), lat=39.462, lon=-0.374)
    offer = dict(_event("Oferta", 3, is_permanent=True, venue="Museo", zone="Paterna"), lat=39.5, lon=-0.3)
    points = [_props(point) for point in vet.map_points([placed, approx, offer, _event("Sin coordenadas", 4, venue="Nada"), dict(_event("Roto", 5), lat="39,5", lon=-0.3), dict(_event("Fuera", 6), lat=91.0, lon=10.0)])]

    assert [point["data-title"] for point in points] == ["En el mapa", "Aproximado", "Oferta"]  # nothing is guessed of a record without numbers in range
    assert (points[0]["data-lat"], points[0]["data-lon"], points[0]["data-basis"], points[0]["data-where"], points[0]["data-address"], points[0]["data-when"]) == ("39.479000", "-0.373500", "address", "Sala Moon", "Carrer de la Lluna, 3", "dom 29/11/2026 · 19:00")
    assert points[0]["data-free"] == "1" and "data-free" not in points[1]
    assert (points[1]["data-where"], points[1]["data-basis"], points[1]["data-zone"]) == ("Ruzafa", "zone", "Ruzafa") and "data-address" not in points[1]  # without a venue or an address, the zone says where
    assert points[2]["data-permanent"] == "1" and "data-basis" not in points[2]
    assert vet.map_points([]) == [] and vet.map_points([_event("Sin coordenadas", 1)]) == []
    assert vet.coordinates({"lat": None, "lon": None}) is None and vet.coordinates({"lat": True, "lon": 1.0}) is None and vet.coordinates({"lat": 39.5, "lon": None}) is None
    assert _texts(vet.map_caption([], [])) == ""
    assert _texts(vet.map_caption([_event("Sin coordenadas", 4)], [])) == "Ninguno de estos eventos tiene coordenadas todavía: están todos en la lista de abajo."
    assert _texts(vet.map_caption([placed], vet.map_points([placed]))) == "1 evento en el mapa | otras categorías"  # one event, one legend: "otro" has the grey


def test_the_map_script_loads_leaflet_from_a_cdn_and_falls_back_to_the_list() -> None:
    script = MAP_JS_PATH.read_text(encoding="utf-8")

    assert "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.js" in script and "https://cdnjs.cloudflare.com/ajax/libs/leaflet/1.9.4/leaflet.min.css" in script
    assert script.count("sha512-") >= 2 and script.count("integrity") >= 2  # subresource integrity on the script and the sheet
    for name in (vet.MAP_ID, vet.MAP_COL_ID, vet.MAP_POINTS_ID, vet.MAP_NOTICE_ID):
        assert f'"{name}"' in script, name  # the script and the tab share the same names
    for attribute in ("data-lat", "data-lon", "data-title", "data-url", "data-when", "data-where", "data-category", "data-color", "data-permanent", "data-basis"):
        assert attribute in script, attribute
    notice = _find(vet.render_valencia_events_tab(), vet.MAP_NOTICE_ID)  # the notice of a map that could not load, in Spanish like the tab, hidden until the script shows it
    assert _plain(notice) == "El mapa no se ha podido cargar. La lista de abajo muestra los mismos eventos." and notice["hidden"] is True
    assert "notice.hidden" in script and "fail" in script
    assert "onerror" in script and "tileerror" in script and "setTimeout" in script  # a script, a sheet or a tile that fails or hangs: the map gives way to the list
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "textContent" in script  # titles come from other sites
    assert "openstreetmap.org/copyright" in script  # the attribution the tiles ask for
    assert "scrollWheelZoom" in script and "circleMarker" in script and "zoomend" in script  # the wheel keeps scrolling the page; events at one place are fanned out again on zoom
    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    assert ".valencia-map" in css and "@media (max-width: 767.98px)" in css


def test_the_switch_of_the_views_keeps_its_labels_on_one_line_on_a_phone() -> None:
    """Four buttons do not fit in 390 px: Bootstrap squeezes them until «Para ti» breaks at its space; the group goes to a second row instead."""

    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    group = re.search(r"html body \.valencia-views \{([^}]*)\}", css)
    button = re.search(r"html body \.valencia-views \.btn \{([^}]*)\}", css)
    assert group is not None and "flex-wrap: wrap" in group.group(1), "the group breaks to a second row instead of squeezing its buttons"
    assert button is not None and "white-space: nowrap" in button.group(1) and "flex: 0 0 auto" in button.group(1), "a label never breaks and a button keeps its width"


def test_the_first_view_is_the_block_where_most_events_lie_and_the_far_ones_are_said() -> None:
    """T-265: one event in Sagunt shrank València to a corner of the map. The view fits the block that holds most of the points — a circle around the median point
    that holds a fixed share of them, never smaller than a couple of kilometres nor larger than the city — and the points outside stay markers, said below the map."""
    script = MAP_JS_PATH.read_text(encoding="utf-8")
    assert "function mainBlock()" in script and "function median(" in script and "function distanceKm(" in script
    for constant in ("BLOCK_SHARE", "BLOCK_MIN_KM", "BLOCK_MAX_KM"):
        assert constant in script, constant
    assert "mainBlock()" in script.split("function fitView()")[1].split("function ")[0], "the fit is the block, not every marker"
    outside = _find(vet.render_valencia_events_tab(), vet.MAP_OUTSIDE_ID)  # under the map, hidden until the script has something to say
    assert outside is not None and outside["hidden"] is True
    assert f'"{vet.MAP_OUTSIDE_ID}"' in script and "fuera de esta vista" in script and "Ver todos" in script, "the script names the element it writes and speaks Spanish"
    fit_all = script.split("function fitAll()")[1].split("\n  function ")[0]
    assert "userMoved = true" in fit_all, "after «Ver todos» the view is the user's"
    assert "fitBounds(" in fit_all, "«Ver todos» fits through the one function of the map, which lowers its floor when a point in another town takes a wider view"


def test_every_fit_of_the_map_lowers_the_floor_and_puts_it_back() -> None:
    """T-284: Leaflet clamps the zoom of a fit to the floor of the map (getBoundsZoom, then setView), so a set of points wider than the floor lets see was cut
    short; only «Ver todos» lowered the floor, inside fitAll. Now one function fits every view: it lowers the floor to ALL_MIN_ZOOM for the call, and the
    floor is MIN_ZOOM afterwards, or the zoom of the fit when that is wider (never below ALL_MIN_ZOOM). The floor is written into map.options, never with
    setMinZoom: a higher floor set through Leaflet zooms the map back up at once."""
    script = MAP_JS_PATH.read_text(encoding="utf-8")
    assert script.count("map.fitBounds(") == 1 and "setMinZoom(" not in script, "one fitBounds of the map, in one function; no floor through Leaflet"
    fit = script.split("function fitBounds(bounds)")[1].split("\n  function ")[0]
    before_the_fit = fit.split("map.fitBounds(")[0]
    assert "map.options.minZoom = ALL_MIN_ZOOM" in before_the_fit, "the floor is lowered for the call"
    assert "map.getBoundsZoom(bounds, false, [FIT_PADDING * 2, FIT_PADDING * 2])" in before_the_fit, "the zoom of the bounds, read with the padding the fit hands Leaflet: both sides"
    assert "map.options.minZoom = Math.min(MIN_ZOOM, zoom)" in before_the_fit, "and back before the fit runs: its clamp is the zoom it computed"
    assert "animate: false" in fit and "fitting = true" in fit and 'map.fire("zoomlevelschange")' in fit.split("map.fitBounds(")[1], "the zoom control learns the floor"
    for caller in ("fitView", "fitAll"):
        body = script.split(f"function {caller}()")[1].split("\n  function ")[0]
        assert "fitBounds(" in body, f"{caller} fits through the one function"
        assert not ("map.fitBounds(" in body or "minZoom" in body or "getBoundsZoom" in body), f"{caller} leaves the floor to that function"


def test_a_point_the_page_of_its_event_pinned_is_an_exact_place() -> None:
    """T-265: the pin of the event's page (``geo_basis`` "page") is where the source says the event is: a plain marker, never dashed, never counted approximate."""
    pinned = dict(_event("Con su pin", 7, venue="Roig Arena", metadata={"geo_basis": "page"}), lat=39.449086, lon=-0.364269)
    (point,) = [_props(item) for item in vet.map_points([pinned])]
    assert (point["data-basis"], point["data-where"], point["data-lat"], point["data-lon"]) == ("page", "Roig Arena", "39.449086", "-0.364269")
    assert "aproximado" not in _texts(vet.map_caption([pinned], vet.map_points([pinned])))
    assert 'getAttribute("data-basis") === "zone"' in MAP_JS_PATH.read_text(encoding="utf-8")  # only the centre of a zone is dashed


def test_the_popup_of_a_marker_never_prints_the_address_twice() -> None:
    """T-281: a source that stores one text as the venue and as its address (a Meetup record) made the popup of the marker print it twice; so does a record
    that names no venue, whose place line already is its address. The ETL keeps the place once (T-281, normalise); a file written before that hands the
    script both texts, and the script drops the line: same text, whatever the case or the spacing."""
    script = MAP_JS_PATH.read_text(encoding="utf-8")
    popup = script.split("function popupFor(point)")[1].split("\n  function ")[0]
    assert 'line(point.address, "valencia-map-popup-muted")' in popup and "sameText(point.address, point.where)" in popup, "the address line waits for a text of its own"
    assert "if (point.address) box.appendChild" not in script, "no address is printed unconditionally"
    same = script.split("function sameText(a, b)")[1].split("\n  function ")[0]
    assert "\\s+" in same and "toLowerCase()" in same, "case and spacing do not make two texts differ"
    repeated = dict(_event("Dos veces", 1, venue="Carrer de la Lluna, 3", address="carrer de la  lluna, 3"), lat=39.479, lon=-0.3735)
    (point,) = [_props(item) for item in vet.map_points([repeated])]
    (point_without_venue,) = [_props(item) for item in vet.map_points([dict(_event("Sin recinto", 2, address="Carrer de la Lluna, 3"), lat=39.479, lon=-0.3735)])]
    assert (point["data-where"], point["data-address"]) == ("Carrer de la Lluna, 3", "carrer de la  lluna, 3")  # both reach the script, which compares them
    assert (point_without_venue["data-where"], point_without_venue["data-address"]) == ("Carrer de la Lluna, 3", "Carrer de la Lluna, 3")  # the place of a record without a venue is its address: said once


def test_on_a_phone_the_popup_of_a_marker_is_narrower_than_the_map_and_gets_room() -> None:
    """T-265: on 390 px the popup was as wide as the map (314 of 314 px) and covered it. Its width follows the width of the map, its height its height, and the map
    makes room when it opens."""
    script = MAP_JS_PATH.read_text(encoding="utf-8")
    assert "function popupOptions()" in script and "map.getSize()" in script, "the popup is sized after the map, not fixed"
    for key in ("POPUP_MAX_WIDTH", "POPUP_WIDTH_SHARE", "maxHeight", "autoPanPadding"):
        assert key in script, key
    assert "popupOptions()" in script.split("function addMarker(")[1].split("function ")[0], "every marker binds a popup sized after the map"
    assert "resizePopups()" in script.split('window.addEventListener("resize"')[1], "a map that changes size sizes its popups again"
    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    selector = "html body .leaflet-popup.valencia-map-popup-wrapper .leaflet-popup-content {"
    rule = css.index(selector)
    before = css[css.rfind("@media (max-width: 767.98px)", 0, rule) : rule]
    assert before.count("{") == before.count("}") + 1, "the rule stands inside the block of the phone, after the rule of the map's height"
    assert "margin: 12px 14px" in css[rule : css.index("}", rule)], "on a phone the content of the popup keeps more of its width for the text"


def test_on_a_phone_the_label_of_the_views_stands_above_the_buttons() -> None:
    """On a phone the group wraps to two rows: centred beside both, the label read as the name of «Mapa» alone. It stands above them, like the label of every control of the bar."""

    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    phone = re.search(r"@media \(max-width: 575\.98px\) \{\s*html body \.valencia-view-row \{([^}]*)\}", css)
    label = re.search(r"html body \.valencia-view-label \{([^}]*)\}", css)
    assert phone is not None and "flex-wrap: wrap" in phone.group(1), "on a phone the row breaks after the label"
    assert label is not None and "flex: 0 0 100%" in label.group(1), "the label takes the whole first line"
    switch = vet._view_switch()
    parts = _typed(switch)
    row, caption = next(parts), next(part for part in parts if part["type"] == "Span")
    assert "valencia-view-row" in row["props"]["className"] and "valencia-view-label" in caption["props"]["className"] and _find(switch, vet.VIEW_ID) is not None


def test_the_star_column_stays_narrow_and_the_title_keeps_its_room() -> None:
    """The star leads the table, so the title is the second column: the room to read it on a phone (the table scrolls sideways before the title shrinks to a word a line) is the title's, never the star's."""

    css = MAP_CSS_PATH.read_text(encoding="utf-8")
    title = re.search(r"html body #valencia-results table th:nth-child\(2\),\s*html body #valencia-results table td:nth-child\(2\) \{([^}]*)\}", css)
    star = re.search(r"html body #valencia-results table th:first-child,\s*html body #valencia-results table td:first-child \{([^}]*)\}", css)
    assert title is not None and "min-width: 12rem" in title.group(1), "the column of the title keeps its room"
    assert star is not None and "width: 2.25rem" in star.group(1) and "min-width" not in star.group(1), "the star takes the width of its button, not the room of the title"
    table = vet.build_events_table([EVENTS[0]])
    assert [th["props"]["children"] for th in _typed(table) if th["type"] == "Th"][:2] == ["", "Evento"]  # the second column the rules name is the title's


# --- the orders --------------------------------------------------------------------------------------


def _ordered(sort_by: str, events: list[dict] | None = None) -> list[str]:
    return _titles(vet.sort_events(events if events is not None else vet.apply_filters(EVENTS, now=NOW, period="all"), sort_by, first_day=TODAY, now=NOW))


def test_the_orders() -> None:
    assert _ordered("start") == _names("BALEJGCFHI")
    assert _ordered("start_desc") == _names("HFCGJELABI")
    assert _ordered("price") == _names("BEGJAFLCHI")  # the free ones first, what states no price last
    assert _ordered("price_desc") == _names("FAJBEGLCHI")
    assert _ordered("newest") == _names("GECFBIAHJL")  # L has no stamp: an older file goes last
    assert _ordered("something else") == _names("BALEJGCFHI")  # an unknown order is the default one


def test_what_began_earlier_comes_after_what_starts_in_the_window() -> None:
    with_ongoing = vet.apply_filters(EVENTS, now=NOW, period="all", include_ongoing=True, include_permanent=True)

    assert _ordered("start", with_ongoing) == _names("BALEJGCFH" + "MD" + "I")  # the festival closes before the exhibition
    assert _ordered("start_desc", with_ongoing)[:-3] == _names("HFCGJELAB") and _ordered("start_desc", with_ongoing)[-3:] == _names("MDI")
    assert _ordered("newest", with_ongoing)[:3] == _names("GEC")


def test_the_events_of_one_run_keep_the_order_by_date_under_newest() -> None:
    same_run = [_event("Lejos", 5, detected=2), _event("Cerca", 1, detected=2), _event("Medio", 3, detected=2)]

    assert _ordered("newest", same_run) == ["Cerca", "Medio", "Lejos"]


def test_sorting_leaves_the_input_alone() -> None:
    events = [_event("B", 2), _event("A", 1)]

    assert _ordered("start", events) == ["A", "B"] and _titles(events) == ["B", "A"]


# --- the callbacks, as the browser calls them ---------------------------------------------------------

SEARCH_CLEAR, PREV, NEXT, CLEAR, SHOW_ALL, VIEW_TODAY = vet.SEARCH_CLEAR_ID, vet.PREV_ID, vet.NEXT_ID, vet.CLEAR_ID, vet.SHOW_ALL_ID, vet.TODAY_ID
FILTERS = (vet.PERIOD_ID, vet.FROM_ID, vet.TO_ID, vet.CATEGORY_ID, vet.ZONE_ID, vet.SOURCE_ID, vet.FREE_ID, vet.ONLY_NEW_ID, vet.ONGOING_ID, vet.SORT_ID)
PREVIOUS = {"stamp": (NOW - timedelta(hours=3)).isoformat(), "n": 1}  # what valencia_state.js hands over
EXTRAS = [_event(f"Extra {index}", 5) for index in range(30)]


def sid(ident) -> str:
    """A component id as the renderer stringifies it: JSON for a pattern id, the text otherwise."""
    return ident if isinstance(ident, str) else json.dumps(ident, sort_keys=True, separators=(",", ":"))


def entry(ident, prop, value) -> dict:
    return {"id": sid(ident), "property": prop, "value": value}


def find(app, marker) -> dict:
    """The callback whose output spec contains ``marker``, as the app lists it for the renderer."""
    return next(cb for cb in app._callback_list if marker in cb["output"])


def call(app, cb, inputs, changed, states=None) -> dict:
    """POST the callback as the browser would and return the outputs it changed, by component id."""
    if cb["output"].startswith(".."):
        outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in cb["output"][2:-2].split("...")]
    else:
        outputs = dict(zip(("id", "property"), cb["output"].rsplit(".", 1), strict=True))  # one output goes as one dict
    body = {"output": cb["output"], "outputs": outputs, "inputs": inputs, "changedPropIds": list(changed), "state": states if states is not None else [{**spec, "value": None} for spec in cb["state"]]}
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code in (200, 204), response.get_data(as_text=True)[-800:]
    if response.status_code == 204:
        return {}  # every output was prevented: a call that is not a user action
    return response.get_json()["response"]


def _prop(answer: dict, comp_id: str, prop: str):
    """One output of an answer; ``None`` when the callback left it alone (an output it did not change is not in the answer)."""
    value = answer.get(comp_id)
    return value.get(prop) if isinstance(value, dict) else None


def _app() -> dash.Dash:
    """A Dash app with the tab's layout and its callbacks, as app.py wires it."""
    app = dash.Dash("test-valencia-events", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = vet.render_valencia_events_tab()
    vet.register_valencia_events_callbacks(app)
    return app


CAL_PREV, CAL_TODAY, CAL_NEXT = vet.CAL_PREV_ID, vet.CAL_TODAY_ID, vet.CAL_NEXT_ID


def _drive(
    app,
    *,
    controls: dict | None = None,
    per_page: int = 25,
    clicks: dict | None = None,
    page: int = 1,
    visit: dict | None = None,
    changed: str | None = None,
    show_permanent: bool = False,
    prefs: dict | None = None,
    view: str = "list",
    month: str | None = None,
    picked: str | None = None,
) -> dict:
    """Call the controller with the controls as they stand, woken by ``changed`` (an ``id.prop`` key).

    Without ``changed``, the browser reports the first control that differs from the opening state.
    ``prefs`` is what valencia_state.js hands over through the preferences store; ``view`` is the
    switch of the views, ``month`` the store of the calendar and ``picked`` the ISO day of the
    calendar that was clicked, as the script hands it over through the store of the picked day.
    """
    controls = {**vet.DEFAULT_CONTROLS, **(controls or {})}
    clicks = {button: None for button in (SEARCH_CLEAR, PREV, NEXT, CLEAR, SHOW_ALL, VIEW_TODAY, CAL_PREV, CAL_TODAY, CAL_NEXT)} | (clicks or {})
    if changed is None:
        key = next((key for key, value in controls.items() if value != vet.DEFAULT_CONTROLS[key]), vet.PERIOD_ID)
        changed = f"{key}.value"
    # In the order of the decorator: Dash hands the arguments positionally, the Inputs first, then the States.
    inputs = [entry(vet.SEARCH_ID, "value", controls[vet.SEARCH_ID]), entry(SEARCH_CLEAR, "n_clicks", clicks[SEARCH_CLEAR])]
    inputs += [entry(key, "value", controls[key]) for key in FILTERS]
    inputs += [entry(vet.SHOW_PERMANENT_ID, "value", [vet.PERMANENT_VALUE] if show_permanent else []), entry(vet.PREFS_ID, "data", prefs), entry(vet.PER_PAGE_ID, "value", per_page)]
    inputs += [entry(button, "n_clicks", clicks[button]) for button in (PREV, NEXT, CLEAR, SHOW_ALL, VIEW_TODAY)]
    inputs += [entry(vet.VIEW_ID, "value", view)] + [entry(button, "n_clicks", clicks[button]) for button in (CAL_PREV, CAL_TODAY, CAL_NEXT)]
    inputs += [entry(vet.DAY_STORE_ID, "data", {"day": picked, "n": 1} if picked else None)]
    states = [entry(vet.PAGE_STORE_ID, "data", page), entry(vet.LAST_VISIT_ID, "data", visit), entry(vet.CAL_MONTH_ID, "data", month)]
    return call(app, find(app, f"{vet.RESULTS_ID}.children"), inputs, [changed], states)


def _table(answer: dict):
    """What the controller put in the results area: the count and the table, or the message."""
    return _prop(answer, vet.RESULTS_ID, "children")


def _count(answer: dict) -> str:
    """The line over the table: ``7 eventos · 3 gratis``."""
    return "".join(_flat(_table(answer)[0]))


def _pager(answer: dict) -> str:
    """The line between the two buttons of the pager."""
    return _flat(_prop(answer, vet.PAGER_ID, "children"))[1]


@pytest.mark.parametrize(
    ("controls", "expected"),
    [
        ({}, "BALEJGC"),
        ({vet.PERIOD_ID: "today"}, "BAL"),
        ({vet.PERIOD_ID: "weekend"}, "BALEJ"),
        ({vet.PERIOD_ID: "this_month"}, "BALEJG"),
        ({vet.PERIOD_ID: "all"}, "BALEJGCFHIK"),  # T-278: "Todas las fechas" lists what is over, last
        ({vet.PERIOD_ID: "custom", vet.FROM_ID: "2026-12-01", vet.TO_ID: "2026-12-20"}, "CF"),
        ({vet.CATEGORY_ID: "infantil"}, "BJ"),
        ({vet.ZONE_ID: "Ruzafa"}, "AG"),
        ({vet.FREE_ID: ["free"]}, "BEG"),
        ({vet.ONGOING_ID: ["ongoing"]}, "BALEJGCM"),
        ({vet.ONGOING_ID: ["ongoing"], vet.SHOW_PERMANENT_ID: ["permanent"]}, "BALEJGCMD"),
        ({vet.SEARCH_ID: "ninos"}, "J"),
        ({vet.SORT_ID: "start_desc"}, "CGJELAB"),
        ({vet.SORT_ID: "price"}, "BEGJALC"),
        ({vet.SORT_ID: "newest"}, "GECBAJL"),
        ({vet.CATEGORY_ID: "fiestas", vet.FREE_ID: ["free"], vet.ONGOING_ID: ["ongoing"]}, "M"),
        ({vet.CATEGORY_ID: "arte", vet.ONGOING_ID: ["ongoing"]}, ""),
        ({vet.CATEGORY_ID: "arte", vet.ONGOING_ID: ["ongoing"], vet.SHOW_PERMANENT_ID: ["permanent"]}, "D"),
    ],
)
def test_the_controller_rebuilds_the_table_for_each_filter(controls: dict, expected: str) -> None:
    answer = _drive(_app(), controls=controls, show_permanent=vet.PERMANENT_VALUE in (controls.get(vet.SHOW_PERMANENT_ID) or []))

    assert _listed(_table(answer)) == _names(expected), (controls, _texts(_table(answer))[:400])


def test_the_counts_follow_the_filters() -> None:
    app = _app()

    assert _count(_drive(app)) == "7 eventos · 3 gratis"
    assert _count(_drive(app, controls={vet.PERIOD_ID: "weekend"})) == "5 eventos · 2 gratis"
    assert _count(_drive(app, controls={vet.CATEGORY_ID: "infantil"})) == "2 eventos · 1 gratis"
    assert _count(_drive(app, controls={vet.SEARCH_ID: "dragón"})) == "1 evento · 0 gratis"
    assert _pager(_drive(app)) == "Mostrando 1–7 de 7 · Página 1 de 1"


def test_a_filter_change_goes_back_to_the_first_page_and_leaves_the_controls_alone() -> None:
    answer = _drive(_app(), controls={vet.PERIOD_ID: "today", vet.CATEGORY_ID: "infantil"}, page=4)

    assert _listed(_table(answer)) == [T["B"]]
    assert answer[vet.PAGE_STORE_ID] == {"data": 1}
    for comp_id in FILTERS:
        assert "value" not in (answer.get(comp_id) or {}), comp_id  # the browser already holds what the user chose (the options of «Fuente» may follow the range, T-278)


def test_the_two_dates_show_only_for_a_custom_range() -> None:
    app = _app()

    chosen = _drive(app, controls={vet.PERIOD_ID: "custom", vet.FROM_ID: "2026-12-01", vet.TO_ID: "2026-12-20"})
    assert _prop(chosen, vet.RANGE_ROW_ID, "hidden") is False
    assert _prop(_drive(app, controls={vet.PERIOD_ID: "today"}), vet.RANGE_ROW_ID, "hidden") is True


@pytest.fixture
def paged(monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
    """The tab with 37 events in the next seven days: two pages of 25."""
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in EVENTS + EXTRAS])
    return _app()


def _disabled(answer: dict) -> dict[str, bool]:
    return {name: button["disabled"] for name, button in _buttons(_prop(answer, vet.PAGER_ID, "children")).items()}


def test_the_pager_walks_the_pages(paged: dash.Dash) -> None:
    first = _drive(paged)
    assert _listed(_table(first)) == _names("BALEJGC") + [f"Extra {index}" for index in range(18)]
    assert _count(first) == "37 eventos · 3 gratis" and _pager(first) == "Mostrando 1–25 de 37 · Página 1 de 2"
    assert _disabled(first) == {PREV: True, NEXT: False}

    second = _drive(paged, page=1, clicks={NEXT: 1}, changed=f"{NEXT}.n_clicks")
    assert _listed(_table(second)) == [f"Extra {index}" for index in range(18, 30)]
    assert _pager(second) == "Mostrando 26–37 de 37 · Página 2 de 2" and second[vet.PAGE_STORE_ID] == {"data": 2}
    assert _disabled(second) == {PREV: False, NEXT: True}

    back = _drive(paged, page=2, clicks={PREV: 1}, changed=f"{PREV}.n_clicks")
    assert back[vet.PAGE_STORE_ID] == {"data": 1} and _pager(back) == "Mostrando 1–25 de 37 · Página 1 de 2"


def test_the_pager_stays_on_the_last_and_the_first_page(paged: dash.Dash) -> None:
    beyond = _drive(paged, page=2, clicks={NEXT: 1}, changed=f"{NEXT}.n_clicks")
    before = _drive(paged, clicks={PREV: 1}, changed=f"{PREV}.n_clicks")

    assert beyond[vet.PAGE_STORE_ID] == {"data": 2} and _pager(beyond) == "Mostrando 26–37 de 37 · Página 2 de 2"
    assert before[vet.PAGE_STORE_ID] == {"data": 1} and _pager(before) == "Mostrando 1–25 de 37 · Página 1 de 2"


def test_the_page_size_and_an_unknown_one(paged: dash.Dash) -> None:
    assert _pager(_drive(paged, per_page=50)) == "Mostrando 1–37 de 37 · Página 1 de 1"
    assert len(_rows(_table(_drive(paged, per_page=50)))) == 37
    assert _pager(_drive(paged, per_page="de ninguna manera")) == "Mostrando 1–25 de 37 · Página 1 de 2"


def test_limpiar_filtros_sets_every_control_back(paged: dash.Dash) -> None:
    answer = _drive(
        paged,
        controls={vet.SEARCH_ID: "zzz", vet.PERIOD_ID: "custom", vet.FROM_ID: "2026-12-10", vet.TO_ID: "2026-12-20", vet.CATEGORY_ID: "cine", vet.ZONE_ID: "Ruzafa", vet.FREE_ID: ["free"], vet.ONLY_NEW_ID: ["new"], vet.ONGOING_ID: ["ongoing"], vet.SORT_ID: "price_desc"},
        page=3,
        clicks={CLEAR: 1},
        changed=f"{CLEAR}.n_clicks",
    )

    assert _listed(_table(answer)) == _names("BALEJGC") + [f"Extra {index}" for index in range(18)]
    assert answer[vet.SEARCH_ID] == {"value": ""}
    assert {key: _prop(answer, key, "value") for key in FILTERS} == {key: vet.DEFAULT_CONTROLS[key] for key in FILTERS}
    assert vet.FROM_ID in answer and vet.TO_ID in answer
    assert answer[vet.PAGE_STORE_ID] == {"data": 1}
    assert _prop(answer, vet.RANGE_ROW_ID, "hidden") is True
    assert vet.SHOW_PERMANENT_ID not in answer  # the switch is a preference, not a filter: "Limpiar" leaves it


# --- what the browser remembers (T-219: the permanent switch; the page size in T-219 finding 5) ----------------


REMEMBERED = {"show_permanent": True, "n": 1}  # what valencia_state.js hands over when the switch was left on


def _pairs(options) -> list[tuple[str, object]]:
    return [(option["label"], option["value"]) for option in options]


def test_the_remembered_switch_is_restored_with_one_call() -> None:
    app = _app()
    answer = _drive(app, prefs=REMEMBERED, changed=f"{vet.PREFS_ID}.data")

    assert answer[vet.SHOW_PERMANENT_ID] == {"value": [vet.PERMANENT_VALUE]}
    assert "oferta permanente" not in _texts(_table(answer))  # within the week, the offer began a month ago: not in the window
    assert _cards(answer[vet.STATS_ID]["children"])[0] == ("12", "Eventos próximos")
    assert ("arte (1)", "arte") in _pairs(_prop(answer, vet.CATEGORY_ID, "options")) and ("Ciutat Vella (3)", "Ciutat Vella") in _pairs(_prop(answer, vet.ZONE_ID, "options"))
    assert _prop(answer, vet.RANGE_ROW_ID, "hidden") is True
    assert vet.SORT_ID not in answer and vet.SEARCH_ID not in answer  # the filters are left as they stand


def test_nothing_remembered_changes_nothing() -> None:
    answer = _drive(_app(), prefs=None, changed=f"{vet.PREFS_ID}.data")

    assert answer == {}  # every output prevented: the tab stays as it was rendered


def test_the_remembered_page_size_is_restored_in_the_same_call(paged: dash.Dash) -> None:
    """The page size the user chose survives a reload (T-219, finding 5): the store carries it with the switch."""
    both = _drive(paged, prefs={"show_permanent": True, "per_page": 50, "n": 2}, per_page=25, changed=f"{vet.PREFS_ID}.data")
    assert both[vet.PER_PAGE_ID] == {"value": 50} and both[vet.SHOW_PERMANENT_ID] == {"value": [vet.PERMANENT_VALUE]}
    assert _pager(both) == "Mostrando 1–37 de 37 · Página 1 de 1" and len(_rows(_table(both))) == 37
    assert _cards(both[vet.STATS_ID]["children"])[0] == ("42", "Eventos próximos")  # 41 events still on and the offer

    size_only = _drive(paged, prefs={"per_page": 100, "n": 1}, per_page=25, changed=f"{vet.PREFS_ID}.data")
    assert size_only[vet.PER_PAGE_ID] == {"value": 100} and vet.SHOW_PERMANENT_ID not in size_only
    assert _pager(size_only) == "Mostrando 1–37 de 37 · Página 1 de 1" and _cards(size_only[vet.STATS_ID]["children"])[0] == ("41", "Eventos próximos")
    # The filters stand as they are, and the page is the first.
    filtered = _drive(paged, controls={vet.SOURCE_ID: "fixture", vet.PERIOD_ID: "today"}, prefs={"per_page": 50, "n": 1}, page=3, changed=f"{vet.PREFS_ID}.data")
    assert _listed(_table(filtered)) == _names("BAL") and filtered[vet.PAGE_STORE_ID] == {"data": 1} and vet.PERIOD_ID not in filtered


def test_the_default_page_size_restores_nothing() -> None:
    for prefs in ({"per_page": 25, "n": 1}, {"per_page": "de ninguna manera", "n": 2}, {"per_page": 7, "n": 3}):
        assert vet._remembered(prefs) == {}, prefs
        assert _drive(_app(), prefs=prefs, changed=f"{vet.PREFS_ID}.data") == {}, prefs
    assert vet._remembered({"per_page": 50}) == {"per_page": 50} and vet._remembered({"per_page": "50"}) == {"per_page": 50}


def test_a_switch_change_renders_the_offers_the_cards_and_the_options() -> None:
    app = _app()
    shown = _drive(app, controls={vet.ONGOING_ID: ["ongoing"]}, show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value")

    assert _listed(_table(shown)) == _names("BALEJGCMD")
    assert "oferta permanente" in _texts(_table(shown))
    assert _cards(shown[vet.STATS_ID]["children"])[0] == ("12", "Eventos próximos")
    assert vet.SHOW_PERMANENT_ID not in shown  # the browser already holds the switch
    hidden = _drive(app, controls={vet.ONGOING_ID: ["ongoing"]}, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert _listed(_table(hidden)) == _names("BALEJGCM") and _cards(hidden[vet.STATS_ID]["children"])[0] == ("11", "Eventos próximos")


def test_the_ics_export_follows_the_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A museum pass that opens next month is exported only while the offers are shown."""
    events = EVENTS + [_event("Abano anual", 30, last_day=394, category="arte", is_permanent=True)]
    monkeypatch.setattr(vet, "load_valencia_events", lambda: [dict(event) for event in events])
    layout = vet.render_valencia_events_tab()
    assert {item["title"] for item in json.loads(_find(layout, "valencia-ics-events")["data-events"])} == set(_names("ABCEFGHJL"))
    assert "⬇ .ics (9)" in _texts(layout)

    shown = _drive(_app(), show_permanent=True, changed=f"{vet.SHOW_PERMANENT_ID}.value")
    assert {item["title"] for item in json.loads(_prop(shown, "valencia-ics-events", "data-events"))} == set(_names("ABCEFGHJL")) | {"Abano anual"}
    assert _flat(_prop(shown, "valencia-ics-export-btn", "children")) == ["⬇ .ics (10)"]


def test_the_x_of_the_search_box_empties_it() -> None:
    answer = _drive(_app(), controls={vet.SEARCH_ID: "zzz"}, clicks={SEARCH_CLEAR: 1}, changed=f"{SEARCH_CLEAR}.n_clicks")

    assert answer[vet.SEARCH_ID] == {"value": ""}
    assert _listed(_table(answer)) == _names("BALEJGC")
    assert vet.SORT_ID not in answer  # the other controls stay as they are


def test_the_button_of_the_notice_lists_the_new_ones_in_the_table() -> None:
    answer = _drive(_app(), visit=PREVIOUS, clicks={SHOW_ALL: 1}, changed=f"{SHOW_ALL}.n_clicks")

    assert _listed(_table(answer)) == _names("GEC")  # every date, the latest detection first
    assert _count(answer) == "3 eventos · 2 gratis"
    assert {key: _prop(answer, key, "value") for key in FILTERS} == {key: vet.NEW_VIEW_CONTROLS[key] for key in FILTERS}
    assert answer[vet.SEARCH_ID] == {"value": ""} and answer[vet.PAGE_STORE_ID] == {"data": 1}


def test_only_the_new_ones_needs_a_previous_visit() -> None:
    app = _app()

    first = _drive(app, controls={vet.ONLY_NEW_ID: ["new"]})
    assert "Todavía no hay una visita anterior" in _texts(_table(first)) and _pager(first) == "0 eventos"
    with_visit = _drive(app, controls={vet.ONLY_NEW_ID: ["new"]}, visit=PREVIOUS)
    assert _listed(_table(with_visit)) == _names("EGC")  # within the next seven days, by date
    assert _count(with_visit) == "3 eventos · 2 gratis"


def test_nothing_matching_explains_how_to_widen() -> None:
    answer = _drive(_app(), controls={vet.SEARCH_ID: "zzz"})

    texts = _texts(_table(answer))
    assert "Ningún evento con estos filtros" in texts and "Limpiar filtros" in texts
    assert _pager(answer) == "0 eventos"
    assert all(_disabled(answer).values())


def test_buttons_just_inserted_change_nothing() -> None:
    app = _app()
    cb = find(app, f"{vet.RESULTS_ID}.children")
    controls = {**vet.DEFAULT_CONTROLS, vet.FREE_ID: ["free"]}
    inputs = [entry(vet.SEARCH_ID, "value", ""), entry(SEARCH_CLEAR, "n_clicks", None)]
    inputs += [entry(key, "value", controls[key]) for key in FILTERS] + [entry(vet.SHOW_PERMANENT_ID, "value", []), entry(vet.PREFS_ID, "data", None), entry(vet.PER_PAGE_ID, "value", 25)]
    inputs += [entry(button, "n_clicks", None) for button in (PREV, NEXT, CLEAR, SHOW_ALL, VIEW_TODAY)]
    inputs += [entry(vet.VIEW_ID, "value", "list")] + [entry(button, "n_clicks", None) for button in (CAL_PREV, CAL_TODAY, CAL_NEXT)]
    inputs += [entry(vet.DAY_STORE_ID, "data", None)]
    states = [entry(vet.PAGE_STORE_ID, "data", 1), entry(vet.LAST_VISIT_ID, "data", None), entry(vet.CAL_MONTH_ID, "data", None)]
    buttons = [SEARCH_CLEAR, PREV, NEXT, CLEAR, SHOW_ALL, VIEW_TODAY, CAL_PREV, CAL_TODAY, CAL_NEXT]

    # The renderer lists every inserted button in changedPropIds, each with n_clicks=None; any of them can come first.
    for first in buttons:
        others = [f"{button}.n_clicks" for button in buttons if button != first]
        assert call(app, cb, inputs, [f"{first}.n_clicks", *others], states) == {}, first


def test_a_failure_is_shown_in_the_tab_and_leaves_the_controls_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(vet, "_view", _broken)
    answer = _drive(_app(), controls={vet.PERIOD_ID: "today"})

    assert "No se pudo actualizar la lista de eventos" in _texts(_table(answer)) and "boom" in _texts(_table(answer))
    assert list(answer) == [vet.RESULTS_ID]


def _notice(app: dash.Dash, data) -> dict:
    return call(app, find(app, f"{vet.NOTICE_ID}.children"), [entry(vet.LAST_VISIT_ID, "data", data)], [f"{vet.LAST_VISIT_ID}.data"])


def test_the_notice_answers_what_the_browser_hands_over() -> None:
    answer = _notice(_app(), PREVIOUS)
    notice = _prop(answer, vet.NOTICE_ID, "children")

    assert _flat(notice[0]) == ["🆕 ", "Nuevos desde tu última visita: 3 eventos"]
    assert ["".join(_flat(item)) for item in notice[1]["props"]["children"]] == [
        "Feria Horeq · mar 01/12/2026 – 02/12/2026 · Feria Valencia",
        "Visita al Mercado Central · dom 29/11/2026 · 10:00 · Mercado Central · Gratis",
        "Meetup de Python · lun 30/11/2026 · 19:00 · Cowork Ruzafa · Gratis",
    ]
    assert answer[vet.NEW_BOX_ID] == {"hidden": False}
    assert answer[vet.SHOW_ALL_ID] == {"children": "Ver los 3 nuevos en la tabla"}
    # The stamp on its own, as an older version of the script sent it.
    assert _notice(_app(), PREVIOUS["stamp"])[vet.NEW_BOX_ID] == {"hidden": False}


def test_the_notice_hides_itself_when_there_is_nothing_new() -> None:
    app = _app()

    # A first visit, a stamp that cannot be read, and what "Marcar como vistos" sends: now.
    for data in (None, {"stamp": None, "n": 1}, "basura", {"stamp": NOW.isoformat(), "n": 2}):
        assert _notice(app, data) == {vet.NOTICE_ID: {"children": ""}, vet.NEW_BOX_ID: {"hidden": True}}, data


# --- what the browser would refuse --------------------------------------------------------------------


def _callback_ids(cb: dict) -> set[str]:
    """The ids a callback touches; a pattern (``ALL``) is not one: it matches as many components as the page holds, none included."""
    outputs = cb["output"][2:-2].split("...") if cb["output"].startswith("..") else [cb["output"]]
    return {spec["id"] for spec in [*cb["inputs"], *cb["state"]] if not str(spec["id"]).startswith("{")} | {part.rsplit(".", 1)[0] for part in outputs}


def _served_ids(app: dash.Dash) -> list[str]:
    """Every component id of the layout as Dash serves it to the renderer."""
    ids: list[str] = []

    def _collect(node) -> None:
        if isinstance(node, dict):
            props = node.get("props")
            if isinstance(props, dict) and isinstance(props.get("id"), str):
                ids.append(props["id"])
            for value in node.values():
                _collect(value)
        elif isinstance(node, list):
            for item in node:
                _collect(item)

    response = app.server.test_client().get("/_dash-layout")
    assert response.status_code == 200, response.get_data(as_text=True)[-400:]
    _collect(response.get_json())
    return ids


def test_every_id_the_callbacks_touch_is_in_the_layout_dash_serves() -> None:
    """The renderer skips a callback while one of its Inputs or Outputs is missing from the page, and nothing says so."""
    served = _served_ids(_app())

    assert len(served) == len(set(served))
    for cb in _app()._callback_list:
        assert _callback_ids(cb) <= set(served), _callback_ids(cb) - set(served)


def test_one_callback_per_output_and_none_at_loading() -> None:
    app = _app()
    outputs = [output for cb in app._callback_list for output in (cb["output"][2:-2].split("...") if cb["output"].startswith("..") else [cb["output"]])]

    assert len(app._callback_list) == 3  # the controller, the notice, the star
    assert len(outputs) == len(set(outputs)) == 37  # 33 of the controller, 3 of the notice, 1 of the star
    assert all(cb["prevent_initial_call"] for cb in app._callback_list)


def test_the_controller_reads_its_arguments_in_the_order_the_renderer_sends_them() -> None:
    """Dash hands the arguments positionally: every Input, then every State, each list in the order of the decorator.
    A parameter out of its place reads the value of another one, and nothing says so until a filter misbehaves."""
    app = _app()
    cb = find(app, f"{vet.RESULTS_ID}.children")
    names = list(inspect.signature(app.callback_map[cb["output"]]["callback"]).parameters)

    assert names == [
        "search", "search_clear", "period", "date_from", "date_to", "category", "zone", "source", "free", "only_new", "ongoing", "sort_by", "show_permanent", "prefs", "per_page",
        "prev_clicks", "next_clicks", "clear_clicks", "show_all_clicks", "today_clicks", "chosen_view", "cal_prev", "cal_today", "cal_next", "day_picked",  # the Inputs
        "current_page", "last_visit", "month_stored",  # the States
    ]
    assert len(names) == len(cb["inputs"]) + len(cb["state"])


def test_no_input_of_the_callbacks_is_a_pattern() -> None:
    """The renderer refuses a pattern Input that matches nothing in the page, and the callback then never runs.

    The day buttons of the calendar exist in the calendar view only: as a pattern Input they silenced the
    whole controller in the list view, with a ReferenceError in the console at every click. The script
    hands the day over through a store instead (T-219)."""
    for cb in _app()._callback_list:
        for spec in [*cb["inputs"], *cb["state"]]:
            assert not str(spec["id"]).startswith("{"), spec


def test_the_script_and_the_tab_share_the_same_names() -> None:
    script = JS_PATH.read_text(encoding="utf-8")

    for name in (vet.NEW_BOX_ID, vet.LAST_VISIT_ID, vet.MARK_SEEN_ID, vet.PREFS_ID, vet.SHOW_PERMANENT_ID, vet.PER_PAGE_ID, vet.VIEW_ID, vet.DAY_STORE_ID):
        assert f'"{name}"' in script, name
    assert '"wt_valencia_last_visit"' in script  # where the browser keeps the previous visit
    assert '"wt_valencia_prefs"' in script and "show_permanent" in script and "per_page" in script and "view" in script  # and what the user chose for the tab
    assert "data-valencia-detected" in script  # the attribute the rows carry
    assert "data-day" in script and "dayPicks" in script  # the attribute a day of the calendar carries, and the count that makes a repeat a change
    assert "set_props" in script and "stamp" in script  # how the stamp reaches the server
    assert "NUEVO" in script
    assert "data-wt-open-tab" in script and '"dashboard-tabs"' in script  # how a link opens the tab (the Digest block)
    assert vet.VALENCIA_TAB_ID == "tab-valencia"
    # The tab reads what the script writes.
    assert vet._visit_stamp({"stamp": (NOW - timedelta(hours=2)).isoformat(), "n": 3}) == NOW - timedelta(hours=2)
    assert vet._visit_stamp((NOW - timedelta(hours=2)).isoformat()) == NOW - timedelta(hours=2)
    assert vet._visit_stamp("2026-11-28T06:00:00") == NOW - timedelta(hours=3)  # without a zone: Valencia time
    for data in (None, "", "basura", {"stamp": "basura", "n": 1}, {"n": 1}, []):
        assert vet._visit_stamp(data) is None, data
