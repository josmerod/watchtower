"""The Cine tab: layout, day bar, selectors, window and empty states (T-151, T-222).

The repositories are swapped for ones over tmp_path, so nothing under ``data/`` is read. The callback is
called the way the browser calls it: POST /_dash-update-component on a Dash app through Flask's test client.
"""

import json
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import dcc, html

from src.web.dashboard.components import cinema_tab

TODAY = date(2026, 11, 28)  # a Saturday
TODAY_ISO = TODAY.isoformat()
NOW = datetime(2026, 11, 28, 18, 40, tzinfo=ZoneInfo("Europe/Madrid"))
YESTERDAY, TOMORROW = "2026-11-27", "2026-11-29"
CITIES = {"Cine Tívoli": "Burjassot", "Cines Babel": "València", "Filmoteca València": "València", "Kinépolis Valencia": "Paterna"}
SESSIONS_FILE = Path("cinema") / "cinema_sessions_latest.json"
STATUS_FILE = Path("cinema") / "cinema_sources_latest.json"


def record(title: str, cinema: str, day: str, time: str, **extra: Any) -> dict[str, Any]:
    """One session as the ETL stores it."""
    return {"title": title, "cinema": cinema, "city": CITIES[cinema], "date": day, "time": time, "source": "test", "version": "", "format": "", "price": None, "original_title": "", "release_date": "", "ticket_url": f"https://tickets.test/{cinema}/{day}/{time}", "film_url": "", **extra}


DUNE = {"version": "VOSE", "room": "Sala 5", "year": 2026, "duration_min": 152, "director": "Denis Villeneuve", "film_url": "https://films.test/dune"}
SESSIONS = [
    record("EL GATO CON SOMBRERO", "Cine Tívoli", TODAY_ISO, "17:00", room="1"),
    record("ARRIBA TUTTO", "Cine Tívoli", TODAY_ISO, "19:30"),
    record("Oro sin ley", "Cines Babel", TODAY_ISO, "16:00", version="VOSE", director="Padraic McKinley", duration_min=115, language="Inglés · subt. Castellano"),
    record("El director", "Cines Babel", TODAY_ISO, "12:00", duration_min=115),
    record("Dune: Parte Tres", "Kinépolis Valencia", TODAY_ISO, "19:20", **DUNE),
    record("Dune: Parte Tres", "Kinépolis Valencia", TODAY_ISO, "15:00", **{**DUNE, "version": "", "format": "IMAX", "room": "Sala 10"}),
    record("Dune: Parte Tres", "Kinépolis Valencia", TOMORROW, "19:20", version="VOSE"),
    record("Oro sin ley", "Cines Babel", TOMORROW, "16:00", version="VOSE"),
    record("GREMLINS", "Filmoteca València", "2026-12-22", "18:00", version="DOB", director="Joe Dante", ticket_url=""),
    record("Lo de ayer", "Cines Babel", YESTERDAY, "16:00"),  # the last run still lists yesterday
]
STATUS = {"generated_at": "2026-11-28T06:12:00+00:00", "reference_day": TODAY_ISO, "sessions": len(SESSIONS), "listings": [{"source": "exhicine", "host": "exhicine.es", "cinema": "Cine Tívoli", "city": "Burjassot", "url": "https://exhicine.es/cine/cine-tivoli/", "sessions": 2, "error": ""}]}
NO_MATCH = "No hay sesiones que coincidan con este día y estos filtros."
NO_DATA = "Aún sin datos: el primer ciclo tarda unos minutos."
NOTHING_PUBLISHED = "No hay sesiones publicadas a partir de hoy."


def _cinema_loggers() -> set[str]:
    """The loggers the tab speaks under: its own, and those of its two repositories. Read off the objects as each test finds them, never typed (T-491)."""
    return {cinema_tab.logger.name, cinema_tab.sessions_repo._logger.name, cinema_tab.status_repo._logger.name}


DAY_CHANGED, WINDOW_CHANGED = ["cinema-day.active_tab"], ["cinema-window.value"]
RELEASES_CHANGED = ["cinema-releases.value"]
FRIDAY, LAST_FRIDAY = "2026-11-27", "2026-11-20"  # the day films open: yesterday, and the Friday before
# Sessions with the release date the ETL stores: one film released this week under two spellings and in two
# cinemas over two days, one released last week, one no source dates, and one dated once in each week.
RELEASE_SESSIONS = [
    record("Nueva", "Cine Tívoli", TODAY_ISO, "19:30", release_date=FRIDAY),
    record("NUEVA", "Cines Babel", TODAY_ISO, "20:00", release_date=FRIDAY),
    record("Nueva", "Kinépolis Valencia", TOMORROW, "19:30", release_date=FRIDAY),
    record("Vieja", "Cine Tívoli", TODAY_ISO, "19:00", release_date=LAST_FRIDAY),
    record("Sin fecha", "Cines Babel", TODAY_ISO, "20:00"),
    record("A medias", "Cines Babel", TODAY_ISO, "21:00", release_date=FRIDAY),
    record("A medias", "Cine Tívoli", TOMORROW, "21:00", release_date=LAST_FRIDAY),
]


# --- reading a layout ---


def walk(component: Any):
    """Every component of a layout, depth first, the parent before its children."""
    yield component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            if child is not None:
                yield from walk(child)
    elif children is not None and not isinstance(children, str):
        yield from walk(children)


def by_id(layout: Any, ident: str) -> Any:
    """The component with ``ident`` as its id."""
    return next(component for component in walk(layout) if getattr(component, "id", None) == ident)


def _class_of(component: Any, needle: str) -> bool:
    return needle in (getattr(component, "className", None) or "")


def texts_of(component: Any) -> list[str]:
    """Every piece of text a layout prints, in the order the page shows it."""
    if isinstance(component, str):
        return [component]
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        return [piece for child in children if child is not None for piece in texts_of(child)]
    return texts_of(children) if children is not None else []


def _oneline(pieces: list[str]) -> str:
    """Pieces of text on one line, spaced as the page shows them (a comma hugs the word before it)."""
    printed = re.sub(r"\s+([,.;:?!])", r"\1", " ".join(pieces))
    return re.sub(r"(?<=\S) {2,}(?=\S)", " ", printed)


def texts(component: Any) -> str:
    """The text of a layout on one line."""
    return _oneline(texts_of(component))


def response_texts(payload: Any) -> list[str]:
    """``texts_of`` for a list as the renderer receives it: plain dicts with a ``props`` key."""
    if isinstance(payload, list):
        return [piece for item in payload for piece in response_texts(item)]
    if isinstance(payload, dict):
        return response_texts(payload.get("props", {}).get("children"))
    return [payload] if isinstance(payload, str) else []


def props_of(payload: Any, ident: str) -> dict[str, Any]:
    """The props of the component with ``ident`` in a list as the renderer receives it; {} when it is not there."""
    if isinstance(payload, list):
        for item in payload:
            found = props_of(item, ident)
            if found:
                return found
    elif isinstance(payload, dict):
        props = payload.get("props", {})
        return props if props.get("id") == ident else props_of(props.get("children"), ident)
    return {}


# --- reading the list of a day: one folded row per film ---


def rows_of(view: Any) -> list[html.Details]:
    """The folded rows inside a view, in order."""
    return [component for component in walk(view) if isinstance(component, html.Details)]


def titles_of(view: Any) -> list[str]:
    """The titles of the rows of a view, in order."""
    return [next(component for component in walk(row) if _class_of(component, "cinema-film-title")).children for row in rows_of(view)]


def _line_of(row: html.Details) -> html.Div:
    """The line of a row: what the summary shows, the title and the start times."""
    return row.children[0].children


def row_chips(row: html.Details) -> list[dbc.Button]:
    """The start times a row prints, in order."""
    return [component for component in walk(_line_of(row)) if isinstance(component, dbc.Button)]


def dimmed(chip: dbc.Button) -> bool:
    """Whether a chip is one of a session that has already started."""
    return getattr(chip, "style", None) == {"opacity": "0.45"}


def where_of(row: html.Details) -> str:
    """What a row says at its right end: the cinema, or how many show the film."""
    return _line_of(row).children[1].children[-1].children


def more_of(row: html.Details) -> str:
    """How many start times a row leaves for its fold, "+N"; "" when it prints them all."""
    counts = [component.children for component in walk(_line_of(row)) if isinstance(component, html.Span) and (getattr(component, "title", None) or "").startswith("Otros ")]
    return counts[0] if counts else ""


def fold_of(row: html.Details) -> list[tuple[str, list[str]]]:
    """The lines of a row's fold: each cinema with the start times it shows, in order."""
    lines = [component for component in row.children[1].children if isinstance(component, html.Div)]
    return [(line.children[0].children, [chip.children for chip in line.children[1:] if isinstance(chip, dbc.Button)]) for line in lines if line.children[0].children]


def about_of(row: html.Details) -> Any:
    """The last line of a row's fold, what the listing says about the film with its page; None when there is none."""
    last = row.children[1].children[-1]
    return None if last.children[0].children else last.children[1]


def tag_of(row: html.Details) -> str:
    """What a row says of its film's release, "Estreno · vie 27 nov"; "" when the film is not a release of the week."""
    tags = [component.children for component in walk(_line_of(row)) if _class_of(component, "cinema-release")]
    return tags[0] if tags else ""


def _write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _point_at(monkeypatch, root: Path) -> None:
    """The tab's repositories over ``root``, and now fixed."""
    monkeypatch.setattr(cinema_tab, "sessions_repo", cinema_tab.CinemaSessionsRepository(root / SESSIONS_FILE))
    monkeypatch.setattr(cinema_tab, "status_repo", cinema_tab.CinemaStatusRepository(root / STATUS_FILE))
    monkeypatch.setattr(cinema_tab, "cinema_now", lambda: NOW)


@pytest.fixture()
def data_dir(tmp_path, monkeypatch) -> Path:
    """A root holding the sample sessions and the status of a run, where the ETL leaves them."""
    _write(tmp_path / SESSIONS_FILE, SESSIONS)
    _write(tmp_path / STATUS_FILE, STATUS)
    _point_at(monkeypatch, tmp_path)
    return tmp_path


@pytest.fixture()
def bare_dir(tmp_path, monkeypatch) -> Path:
    """A root where the ETL has not written anything yet."""
    _point_at(monkeypatch, tmp_path)
    return tmp_path


@pytest.fixture()
def release_dir(tmp_path, monkeypatch) -> Path:
    """A root holding sessions that carry release dates."""
    _write(tmp_path / SESSIONS_FILE, RELEASE_SESSIONS)
    _write(tmp_path / STATUS_FILE, STATUS)
    _point_at(monkeypatch, tmp_path)
    return tmp_path


def _app() -> dash.Dash:
    """A Dash app holding the tab's layout and its callback."""
    app = dash.Dash("test-cinema-tab", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = cinema_tab.render_cinema_tab()
    cinema_tab.register_cinema_callbacks(app)
    return app


def redraw(app: dash.Dash, day: str = TODAY_ISO, cinema: str = "all", version: str = "all", window: str = "soon", changed: list[str] | None = None, releases: bool = False) -> Any:
    """Change the day or a control the way the browser does; the list that comes back, as the renderer receives it."""
    callback = next(cb for cb in app._callback_list if cb["output"] == "cinema-results.children")
    inputs = [{"id": "cinema-day", "property": "active_tab", "value": day}, {"id": "cinema-cinema-filter", "property": "value", "value": cinema}, {"id": "cinema-version-filter", "property": "value", "value": version}, {"id": "cinema-window", "property": "value", "value": window}, {"id": "cinema-releases", "property": "value", "value": releases}]
    body = {"output": callback["output"], "outputs": {"id": "cinema-results", "property": "children"}, "inputs": inputs, "changedPropIds": changed if changed is not None else DAY_CHANGED, "state": []}
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-800:]
    return response.get_json()["response"]["cinema-results"]["children"]  # Dash groups the outputs by component


def call(app: dash.Dash, *, day: str = TODAY_ISO, cinema: str = "all", version: str = "all", window: str = "soon", changed: list[str] | None = None, releases: bool = False) -> str:
    """The text of the list that comes back."""
    return _oneline(response_texts(redraw(app, day, cinema, version, window, changed, releases)))


# --- the layout, as drawn when the tab is opened ---


class TestLayout:
    def test_today_comes_first_on_the_day_bar_and_the_selectors_sit_over_the_list_with_the_counts(self, data_dir):
        layout = cinema_tab.render_cinema_tab()

        assert isinstance(layout, dbc.Container) and layout.fluid
        assert "🎬 Cine" in texts(layout)
        bar = by_id(layout, "cinema-day")
        assert isinstance(bar, dbc.Tabs) and bar.active_tab == TODAY_ISO
        assert [tab.tab_id for tab in bar.children] == [TODAY_ISO, TOMORROW, "2026-12-22"]
        assert [tab.label for tab in bar.children] == ["Hoy · sáb 28 nov", "Mañana · dom 29 nov", "mar 22 dic"]

        # The selectors are drawn with the list, inside it, each with the value that goes with the day.
        results = by_id(layout, "cinema-results")
        assert all(component in walk(results) for component in (by_id(layout, "cinema-cinema-filter"), by_id(layout, "cinema-version-filter"), by_id(layout, "cinema-window"), by_id(layout, "cinema-releases")))
        cinema_filter = by_id(layout, "cinema-cinema-filter")
        assert isinstance(cinema_filter, dcc.Dropdown)
        assert cinema_filter.options == [{"label": "Todos los cines", "value": "all"}, {"label": "Cine Tívoli · Burjassot", "value": "Cine Tívoli"}, {"label": "Cines Babel · València", "value": "Cines Babel"}, {"label": "Kinépolis Valencia · Paterna", "value": "Kinépolis Valencia"}, {"label": "Filmoteca València · València", "value": "Filmoteca València"}]
        assert cinema_filter.value == "all" and cinema_filter.clearable is False  # the value shown is one of the options
        version_filter = by_id(layout, "cinema-version-filter")
        assert version_filter.options == [{"label": "Todas las versiones", "value": "all"}, {"label": "VOSE · 4", "value": "VOSE"}, {"label": "DOB · 1", "value": "DOB"}]
        assert version_filter.value == "all" and version_filter.clearable is False
        window = by_id(layout, "cinema-window")
        assert window.options == [{"label": "Próximas 3 horas", "value": "soon"}, {"label": "Todo el día", "value": "day"}]
        assert (window.value, window.clearable, window.disabled) == ("soon", False, False)

        shown = texts(results)
        assert "Hoy, sábado 28 de noviembre · 2 películas · 2 sesiones · 2 cines" in shown  # what starts between 18:40 and 21:40
        assert "De 18:40 a 21:40 · en todo el día: 5 películas y 6 sesiones" in shown  # and what the selector shows
        assert "Lo de ayer" not in shown and "GREMLINS" not in shown

    def test_the_list_is_one_folded_row_per_film_in_the_order_of_what_can_be_seen_soonest(self, data_dir):
        view = cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW)

        assert titles_of(view) == ["Dune: Parte Tres", "ARRIBA TUTTO"]  # 19:20 before 19:30; the films whose sessions have started are not in the window
        rows = rows_of(view)
        assert all(isinstance(row, html.Details) and row.open is False and "cinema-film" in row.className for row in rows), "each film opens on a click, closed until then"
        assert [where_of(row) for row in rows] == ["Kinépolis Valencia", "Cine Tívoli"]
        assert [[chip.children for chip in row_chips(row)] for row in rows] == [["19:20 · VOSE"], ["19:30"]]
        assert not [node for node in walk(view) if isinstance(node, (dbc.Card, dbc.Row, dbc.Col))], "a card lifts under the pointer and stands 720 px tall off-screen under the legacy sheets"
        assert "cinema-card" in view.children[1].className  # the sheet's rules for the names' column and the chips' size are keyed to this class

    def test_the_whole_day_shows_the_sessions_that_have_started_too_dimmed_and_last(self, data_dir):
        view = cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW, window=cinema_tab.DAY)

        assert titles_of(view) == ["Dune: Parte Tres", "ARRIBA TUTTO", "El director", "EL GATO CON SOMBRERO", "Oro sin ley"]  # then the films with nothing left to start, by title
        dune = rows_of(view)[0]
        assert [(chip.children, dimmed(chip)) for chip in row_chips(dune)] == [("19:20 · VOSE", False), ("15:00 · IMAX", True)]
        assert all(dimmed(chip) for row in rows_of(view)[2:] for chip in row_chips(row))
        shown = texts(view)
        assert "Hoy, sábado 28 de noviembre · 5 películas · 6 sesiones · 3 cines" in shown and "De 18:40 a 21:40" not in shown

    def test_another_day_is_shown_whole_and_its_window_selector_is_fixed(self, data_dir):
        view = cinema_tab.results_view(SESSIONS, TOMORROW, NOW)

        assert titles_of(view) == ["Oro sin ley", "Dune: Parte Tres"]  # by time: 16:00 before 19:20
        assert not any(dimmed(chip) for row in rows_of(view) for chip in row_chips(row))  # nothing of tomorrow has started
        assert "Mañana, domingo 29 de noviembre · 2 películas · 2 sesiones · 2 cines" in texts(view)
        assert (by_id(view, "cinema-window").value, by_id(view, "cinema-window").disabled) == ("day", True)

    def test_a_row_prints_a_few_start_times_and_counts_the_rest_which_wait_in_the_fold(self):
        times = ["19:00", "19:30", "20:00", "20:30", "21:00", "21:30", "22:00", "22:30"]
        (row,) = rows_of(cinema_tab.results_view([record("Larga", "Cine Tívoli", TODAY_ISO, time) for time in times], TODAY_ISO, NOW, window=cinema_tab.DAY))

        assert [chip.children for chip in row_chips(row)] == times[: cinema_tab.ROW_CHIPS]
        assert more_of(row) == "+2"
        assert fold_of(row) == [("Cine Tívoli", times)]

    def test_a_film_in_two_cinemas_is_one_row_and_the_fold_has_a_line_for_each(self):
        sessions = [record("Dune", "Cine Tívoli", TODAY_ISO, "18:00"), record("dune", "Cine Tívoli", TODAY_ISO, "22:00"), record("DUNE", "Kinépolis Valencia", TODAY_ISO, "19:20", version="VOSE"), record("Otra", "Cines Babel", TODAY_ISO, "10:00")]  # the ETL lists Cine Tívoli first

        whole = cinema_tab.results_view(sessions, TODAY_ISO, NOW, window=cinema_tab.DAY)
        assert titles_of(whole) == ["Dune", "Otra"]  # one row however the listings spell it; the spelling most sessions use, ties in the order of the list
        dune = rows_of(whole)[0]
        assert [(chip.children, dimmed(chip)) for chip in row_chips(dune)] == [("19:20 · VOSE", False), ("22:00", False), ("18:00", True)]  # what can still be seen, then what has started
        assert where_of(dune) == "en 2 cines"
        assert fold_of(dune) == [("Kinépolis Valencia", ["19:20 · VOSE"]), ("Cine Tívoli", ["18:00", "22:00"])]  # cinemas by when each shows it next, a cinema's own times by clock

        # Two cinemas at the same time share a start time on the row and keep a chip each in the fold.
        shared = [record("Dune", "Cine Tívoli", TODAY_ISO, "19:20"), record("Dune", "Kinépolis Valencia", TODAY_ISO, "19:20", version="VOSE"), record("Dune", "Cines Babel", TODAY_ISO, "19:20")]
        (row,) = rows_of(cinema_tab.results_view(shared, TODAY_ISO, NOW))
        assert [(chip.children, chip.href, chip.title) for chip in row_chips(row)] == [
            ("19:20", "https://tickets.test/Cine Tívoli/2026-11-28/19:20", "Cine Tívoli · Cines Babel"),
            ("19:20 · VOSE", "https://tickets.test/Kinépolis Valencia/2026-11-28/19:20", "Kinépolis Valencia"),
        ]
        assert fold_of(row) == [("Cine Tívoli", ["19:20"]), ("Kinépolis Valencia", ["19:20 · VOSE"]), ("Cines Babel", ["19:20"])]

    def test_the_fold_ends_with_what_the_listing_says_about_the_film_and_its_page_and_the_row_links_nowhere(self, data_dir):
        dune = rows_of(cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW))[0]

        assert not [node for node in walk(dune.children[0]) if isinstance(node, html.A)], "a click anywhere on the row but its chips opens the fold"
        title = next(node for node in walk(dune.children[0]) if _class_of(node, "cinema-film-title"))
        assert title.title == "Dune: Parte Tres · 2026 · 152 min · Denis Villeneuve"  # the whole title, which the row may cut, then the facts
        bare = rows_of(cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW))[1]
        assert next(node for node in walk(bare.children[0]) if _class_of(node, "cinema-film-title")).title == "ARRIBA TUTTO"
        about = about_of(dune)
        assert texts(about) == "2026 · 152 min · Denis Villeneuve Ficha de la película"
        (link,) = [node for node in walk(about) if isinstance(node, html.A)]
        assert (link.children, link.href, link.target, link.rel) == ("Ficha de la película", "https://films.test/dune", "_blank", "noopener noreferrer")

    def test_the_fold_of_a_film_the_listing_barely_describes_says_what_there_is(self):
        plain = [record("Sin ficha", "Cine Tívoli", TODAY_ISO, "19:00", film_url="", duration_min=None, year=None, director="")]
        assert about_of(rows_of(cinema_tab.results_view(plain, TODAY_ISO, NOW))[0]) is None
        with_page = [record("Con ficha", "Cine Tívoli", TODAY_ISO, "19:00", film_url="https://films.test/una", duration_min=95)]
        assert texts(about_of(rows_of(cinema_tab.results_view(with_page, TODAY_ISO, NOW))[0])) == "95 min Ficha de la película"

    def test_a_chip_opens_the_ticket_page_in_a_new_tab_and_one_without_a_page_goes_nowhere(self, data_dir):
        dune = rows_of(cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW))[0]
        (chip,) = row_chips(dune)
        assert (chip.children, chip.href, chip.disabled, chip.target, chip.rel) == ("19:20 · VOSE", "https://tickets.test/Kinépolis Valencia/2026-11-28/19:20", False, "_blank", "noopener noreferrer")

        later = cinema_tab.results_view(SESSIONS, "2026-12-22", NOW)
        (chip,) = row_chips(rows_of(later)[0])
        assert (chip.children, chip.href, chip.disabled, getattr(chip, "target", None)) == ("18:00 · DOB", None, True, None)  # still listed
        assert fold_of(rows_of(later)[0]) == [("Filmoteca València", ["18:00 · DOB"])]
        assert "martes 22 de diciembre · 1 película · 1 sesión · 1 cine" in texts(later)

    def test_every_published_day_is_on_the_bar_even_a_month_of_them(self, bare_dir):
        month = [record("Película", "Cine Tívoli", (TODAY + timedelta(days=offset)).isoformat(), "17:00") for offset in range(40)]
        _write(bare_dir / SESSIONS_FILE, month)
        app = _app()
        labels = [tab.label for tab in by_id(app.layout, "cinema-day").children]

        assert len(labels) == 40  # the dashboard styles every tab list as one row that scrolls sideways
        assert labels[:5] == ["Hoy · sáb 28 nov", "Mañana · dom 29 nov", "lun 30", "mar 1 dic", "mié 2"]
        assert labels[-6:] == ["vie 1 ene", "sáb 2", "dom 3", "lun 4", "mar 5", "mié 6"]
        shown = texts(by_id(app.layout, "cinema-results"))
        assert "Hoy, sábado 28 de noviembre" in shown and "en todo el día: 1 película y 1 sesión" in shown  # 17:00 has started: nothing in the window, the whole day is one button away
        assert "Hoy ya no queda ninguna sesión por empezar." in shown
        assert "El calendario" not in texts(app.layout)  # nothing is left out, so nothing has to be said about it

        assert "miércoles 6 de enero · 1 película · 1 sesión · 1 cine" in call(app, day="2027-01-06")

    def test_the_footer_names_the_sites_and_when_they_were_read(self, data_dir):
        layout = cinema_tab.render_cinema_tab()

        assert "Fuentes: exhicine.es, cinesbabel.com, ivc.gva.es, filmaffinity.com · Actualizado: 28 nov 2026 · 07:12" in texts(layout)  # 06:12 UTC, seven in València in November

        links = [link for link in walk(layout) if isinstance(link, html.A)]
        assert [(link.children, link.href) for link in links[-4:]] == [("exhicine.es", "https://exhicine.es"), ("cinesbabel.com", "https://cinesbabel.com"), ("ivc.gva.es", "https://ivc.gva.es"), ("filmaffinity.com", "https://www.filmaffinity.com")]
        assert all(link.target == "_blank" and link.rel == "noopener noreferrer" for link in links)  # the dashboard's address does not travel to the sites
        assert "Sin actualizar" not in texts(layout)

    def test_the_checkbox_sits_in_the_bar_unticked_and_the_rows_of_the_releases_say_what_they_are(self, release_dir):
        layout = cinema_tab.render_cinema_tab()
        results = by_id(layout, "cinema-results")

        checkbox = by_id(layout, "cinema-releases")
        assert isinstance(checkbox, dbc.Checkbox) and (checkbox.label, checkbox.value, getattr(checkbox, "disabled", None)) == ("Estrenos de la semana", False, None)
        bar = results.children.children[0]  # the line of controls, drawn with the list
        assert checkbox in walk(bar) and by_id(layout, "cinema-window") in walk(bar)
        assert _class_of(bar, "d-grid") and _class_of(bar, "d-md-flex")  # one control per line on a phone, one line from 768 px on

        shown = texts(results)
        assert "Hoy, sábado 28 de noviembre · 4 películas · 5 sesiones · 2 cines" in shown  # unticked, the list is the whole window
        assert "semana" not in shown  # and nothing is said of releases
        assert titles_of(results) == ["Vieja", "Nueva", "Sin fecha", "A medias"]  # by what can be seen soonest: 19:00, 19:30, 20:00, 21:00
        assert [tag_of(row) for row in rows_of(results)] == ["", "Estreno · vie 27 nov", "", ""]  # the film released this week says so, ticked or not


# --- nothing to show ---


class TestEmptyState:
    """Nothing to list: quietly, and without the log saying a failure where there is none (T-222)."""

    def test_before_the_first_cycle_the_tab_says_so_in_one_line_offers_no_controls_and_logs_no_failure(self, bare_dir, caplog):
        with caplog.at_level(logging.INFO):
            layout = cinema_tab.render_cinema_tab()

        assert "🎬 Cine" in texts(layout)
        assert texts(by_id(layout, "cinema-results")) == NO_DATA
        assert not [node for node in walk(layout) if isinstance(node, dbc.Alert)]  # expected after a deploy, so no banner
        for ident in ("cinema-day", "cinema-cinema-filter", "cinema-version-filter", "cinema-window"):
            with pytest.raises(StopIteration):
                by_id(layout, ident)
        # Two files not written yet: two INFO lines, and not the two ERROR and two WARNING lines there used to be.
        logged = [record for record in caplog.records if record.name in _cinema_loggers()]
        assert [(record.levelname, record.getMessage()) for record in logged] == [
            ("INFO", "cinema_sessions_latest.json is not written yet: the first cycle after a deploy writes it"),
            ("INFO", "cinema_sources_latest.json is not written yet: the first cycle after a deploy writes it"),
        ]

    def test_the_sessions_show_as_soon_as_the_first_cycle_writes_them(self, bare_dir):
        assert NO_DATA in texts(cinema_tab.render_cinema_tab())

        _write(bare_dir / SESSIONS_FILE, SESSIONS)  # the first cycle is over
        _write(bare_dir / STATUS_FILE, STATUS)

        shown = texts(cinema_tab.render_cinema_tab())  # the same repositories, well within the hour their cache lasts
        assert "Hoy, sábado 28 de noviembre · 2 películas · 2 sesiones · 2 cines" in shown
        assert "Actualizado: 28 nov 2026 · 07:12" in shown and NO_DATA not in shown

    def test_a_file_with_nothing_from_today_on_says_that_and_not_that_it_is_missing(self, data_dir):
        _write(data_dir / SESSIONS_FILE, [record("Lo de ayer", "Cines Babel", YESTERDAY, "16:00")])

        assert texts(by_id(cinema_tab.render_cinema_tab(), "cinema-results")) == NOTHING_PUBLISHED

    @pytest.mark.parametrize("payload", ["{not json", '{"sessions": []}', [{"title": "sin cine ni día"}], [1, "dos", None]], ids=["broken json", "not a list", "record without the essentials", "not records"])
    def test_an_unreadable_file_reads_as_nothing_published_and_only_a_failure_to_read_it_is_logged(self, bare_dir, caplog, payload):
        _write(bare_dir / SESSIONS_FILE, payload)
        with caplog.at_level(logging.INFO):
            shown = texts(cinema_tab.render_cinema_tab())

        assert NOTHING_PUBLISHED in shown
        # A file that is there and cannot be read is a failure, unlike one not written yet: the tab says so, once. The repository's
        # own line is at DEBUG since T-454, so it is not among the loud ones.
        loud = [record.levelname for record in caplog.records if record.name in _cinema_loggers() and record.levelname in {"ERROR", "WARNING"}]
        assert loud == (["WARNING"] if payload == "{not json" else [])


# --- what the last run could not read ---


class TestSourceStatus:
    def test_the_cinemas_the_last_run_could_not_read_are_named_under_the_list(self, data_dir):
        _write(data_dir / STATUS_FILE, {**STATUS, "listings": [*STATUS["listings"], {"source": "filmaffinity", "cinema": "Kinépolis Valencia", "sessions": 0, "error": "HTTP 403"}, {"source": "babel", "cinema": "Cines Babel", "sessions": 0, "error": "timeout"}]})
        shown = texts(cinema_tab.render_cinema_tab())

        assert "Sin actualizar en la última lectura: Kinépolis Valencia, Cines Babel Sus sesiones pueden faltar o ser de un día anterior." in shown
        assert "Cine Tívoli" not in shown.split("Sin actualizar")[1]  # the listing that answered is not named

    def test_a_listing_without_a_name_is_named_by_its_page(self):
        note = cinema_tab.unread_note({"listings": [{"source": "exhicine", "url": "https://cinema.test/listing", "error": "HTTP 403"}, {"source": "babel", "error": "HTTP 500"}]})

        assert texts(note) == "Sin actualizar en la última lectura: https://cinema.test/listing, un cine Sus sesiones pueden faltar o ser de un día anterior."

    def test_without_a_status_file_the_list_still_comes_and_nothing_is_claimed_about_the_sources(self, bare_dir):
        _write(bare_dir / SESSIONS_FILE, SESSIONS)
        shown = texts(cinema_tab.render_cinema_tab())

        assert "2 películas · 2 sesiones · 2 cines" in shown
        assert "Sin actualizar" not in shown and "Actualizado" not in shown

    def test_a_listing_with_no_error_leaves_no_note(self, data_dir):
        assert cinema_tab.unread_note(STATUS) is None
        assert cinema_tab.unread_note({}) is None


# --- the list follows the day, the filters and the window, through the endpoint the browser calls ---


class TestCallback:
    def test_one_callback_redraws_the_list_and_only_runs_on_a_change(self, data_dir):
        callback = next(cb for cb in _app()._callback_list if cb["output"] == "cinema-results.children")

        assert [(spec["id"], spec["property"]) for spec in callback["inputs"]] == [("cinema-day", "active_tab"), ("cinema-cinema-filter", "value"), ("cinema-version-filter", "value"), ("cinema-window", "value"), ("cinema-releases", "value")]
        assert callback["state"] == [] and callback["prevent_initial_call"] is True

    def test_another_day_is_shown_whole_with_its_window_fixed(self, data_dir):
        drawn = redraw(_app(), TOMORROW)

        assert "Mañana, domingo 29 de noviembre · 2 películas · 2 sesiones · 2 cines" in _oneline(response_texts(drawn))
        assert "Dune: Parte Tres" in _oneline(response_texts(drawn)) and "ARRIBA TUTTO" not in _oneline(response_texts(drawn))
        assert (props_of(drawn, "cinema-window")["value"], props_of(drawn, "cinema-window")["disabled"]) == ("day", True)

    def test_coming_back_to_today_starts_it_on_the_next_three_hours_whatever_the_window_held(self, data_dir):
        """The selectors hold their value from one draw to the next: with a new day the window is the one the previous day showed."""
        drawn = redraw(_app(), TODAY_ISO, window="day", changed=DAY_CHANGED)

        assert "Hoy, sábado 28 de noviembre · 2 películas · 2 sesiones · 2 cines" in _oneline(response_texts(drawn))
        assert props_of(drawn, "cinema-window")["value"] == "soon"

    def test_the_whole_day_when_asked_for(self, data_dir):
        drawn = redraw(_app(), window="day", changed=WINDOW_CHANGED)

        assert "Hoy, sábado 28 de noviembre · 5 películas · 6 sesiones · 3 cines" in _oneline(response_texts(drawn))
        assert props_of(drawn, "cinema-window")["value"] == "day"

    def test_one_cinema(self, data_dir):
        shown = call(_app(), cinema="Cine Tívoli", window="day", changed=["cinema-cinema-filter.value"])

        assert "Hoy, sábado 28 de noviembre · 2 películas · 2 sesiones · 1 cine" in shown
        assert "17:00" in shown and "19:30" in shown
        assert "Kinépolis Valencia" not in shown and "Cines Babel" not in shown

    def test_one_version(self, data_dir):
        shown = call(_app(), version="VOSE", window="day", changed=["cinema-version-filter.value"])

        assert "2 películas · 2 sesiones · 2 cines" in shown
        assert "19:20 · VOSE" in shown and "16:00 · VOSE" in shown
        assert "15:00" not in shown and "EL GATO" not in shown

    def test_day_and_cinema_together(self, data_dir):
        shown = call(_app(), day=TOMORROW, cinema="Cines Babel", changed=["cinema-cinema-filter.value"])

        assert "Mañana, domingo 29 de noviembre · 1 película · 1 sesión · 1 cine" in shown
        assert "Oro sin ley" in shown and "Dune" not in shown

    def test_a_day_with_nothing_for_that_cinema_and_version(self, data_dir):
        assert NO_MATCH in call(_app(), cinema="Cine Tívoli", version="VOSE", window="day", changed=["cinema-version-filter.value"])
        assert NO_MATCH in call(_app(), day="2027-01-01")

    def test_a_cinema_with_nothing_on_that_day_says_so_and_its_day_finds_it(self, data_dir):
        assert NO_MATCH in call(_app(), day=TOMORROW, cinema="Filmoteca València", changed=["cinema-cinema-filter.value"])

        shown = call(_app(), day="2026-12-22", cinema="Filmoteca València")
        assert "martes 22 de diciembre · 1 película · 1 sesión · 1 cine" in shown and "GREMLINS" in shown

    def test_when_nothing_starts_in_the_window_the_list_says_how_to_see_the_rest_of_the_day(self, data_dir):
        shown = call(_app(), cinema="Cines Babel", changed=["cinema-cinema-filter.value"])

        assert "Hoy ya no queda ninguna sesión por empezar." in shown  # 12:00 and 16:00 have both started
        assert "«Todo el día» muestra las que han pasado: 2 películas · 2 sesiones · 1 cine." in shown
        assert "Dune" not in shown

        _write(data_dir / SESSIONS_FILE, [*SESSIONS, record("Tarde", "Filmoteca València", TODAY_ISO, "23:30")])
        shown = call(_app(), cinema="Filmoteca València", changed=["cinema-cinema-filter.value"])

        assert "Nada empieza en las próximas 3 horas (18:40 a 21:40)." in shown  # 23:30 is after the window
        assert "La próxima sesión empieza a las 23:30 · «Todo el día» muestra 1 película · 1 sesión · 1 cine." in shown

    def test_a_failure_while_reading_shows_in_the_list_and_in_the_log(self, data_dir, monkeypatch, caplog):
        app = _app()  # drawn while the file can still be read

        def broken():
            raise RuntimeError("file locked")

        monkeypatch.setattr(cinema_tab, "load_sessions", broken)
        with caplog.at_level(logging.ERROR, logger=cinema_tab.logger.name):
            shown = call(app)

        assert "No se pudo actualizar la lista: RuntimeError: file locked" in shown  # the type before the message (T-410)
        assert "Cine: could not update the list" in caplog.text


# --- the releases of the week ---


class TestReleases:
    """The checkbox that keeps only the films released this week, and the tag that says which films they are."""

    def test_the_week_is_monday_to_sunday_and_reads_so(self):
        assert cinema_tab.week_of(TODAY) == (date(2026, 11, 23), date(2026, 11, 29))  # a Saturday
        assert cinema_tab.week_of(date(2026, 11, 29)) == (date(2026, 11, 23), date(2026, 11, 29))  # Sunday closes it
        assert cinema_tab.week_of(date(2026, 11, 30)) == (date(2026, 11, 30), date(2026, 12, 6))  # Monday opens the next one
        assert cinema_tab.week_of(date(2027, 1, 1)) == (date(2026, 12, 28), date(2027, 1, 3))  # over the end of the year
        assert cinema_tab.week_label((date(2026, 11, 23), date(2026, 11, 29))) == "lun 23 nov a dom 29 nov"
        assert cinema_tab.week_label((date(2026, 12, 28), date(2027, 1, 3))) == "lun 28 dic a dom 3 ene"

    def test_a_film_is_a_release_of_the_week_only_when_a_source_dates_it_and_every_date_is_in_the_week(self):
        week = cinema_tab.week_of(TODAY)

        assert cinema_tab.releases_of_week(RELEASE_SESSIONS, week) == {"nueva": date(2026, 11, 27)}  # whatever case, cinema or day its sessions come in
        assert cinema_tab.releases_of_week([], week) == {}
        unreadable = [record("A", "Cine Tívoli", TODAY_ISO, "19:00", release_date=value) for value in ("2026-13-45", "27/11/2026", "no es una fecha", None)]
        assert cinema_tab.releases_of_week(unreadable, week) == {}
        twice = [*RELEASE_SESSIONS[:1], record("NUEVA", "Cine Tívoli", TODAY_ISO, "21:00", release_date="2026-11-26")]
        assert cinema_tab.releases_of_week(twice, week) == {"nueva": date(2026, 11, 26)}  # dated twice in the week: the first day
        assert cinema_tab.releases_of_week(RELEASE_SESSIONS, cinema_tab.week_of(date(2026, 12, 1))) == {}  # the week after: nothing here came out then

    def test_with_the_box_ticked_only_the_releases_are_listed_whatever_the_day_the_filters_or_the_window(self):
        for day in (TODAY_ISO, TOMORROW):
            for cinema in ("all", "Cine Tívoli", "Cines Babel", "Kinépolis Valencia"):
                for window in (cinema_tab.SOON, cinema_tab.DAY):
                    view = cinema_tab.results_view(RELEASE_SESSIONS, day, NOW, cinema=cinema, window=window, releases=True)
                    listed = {title.casefold() for title in titles_of(view)}
                    assert listed <= cinema_tab.releases_of_week(RELEASE_SESSIONS, cinema_tab.week_of(date.fromisoformat(day))).keys()

        assert titles_of(cinema_tab.results_view(RELEASE_SESSIONS, TODAY_ISO, NOW, releases=True)) == ["Nueva"]  # 19:30 and 20:00, both in the window
        assert titles_of(cinema_tab.results_view(RELEASE_SESSIONS, TOMORROW, NOW, releases=True)) == ["Nueva"]
        assert titles_of(cinema_tab.results_view(RELEASE_SESSIONS, TODAY_ISO, NOW, cinema="Cine Tívoli", window=cinema_tab.DAY, releases=True)) == ["Nueva"]  # not Vieja: last week's
        assert rows_of(cinema_tab.results_view(RELEASE_SESSIONS, TODAY_ISO, NOW, cinema="Cines Babel", version="VOSE", releases=True)) == []  # and the filters still apply first

        # The week is the one of the day being looked at.
        next_week = [record("Próxima", "Cine Tívoli", "2026-12-01", "19:00", release_date="2026-11-30"), record("Nueva", "Cine Tívoli", "2026-12-01", "20:00", release_date=FRIDAY)]
        view = cinema_tab.results_view(next_week, "2026-12-01", NOW, releases=True)
        assert titles_of(view) == ["Próxima"] and [tag_of(row) for row in rows_of(view)] == ["Estreno · lun 30 nov"]
        assert "Estrenos de la semana: del lun 30 nov a dom 6 dic" in texts(view)

    def test_ticked_the_counts_tell_of_the_releases_alone_and_the_notes_name_the_week(self):
        view = cinema_tab.results_view(RELEASE_SESSIONS, TODAY_ISO, NOW, releases=True)

        shown = texts(view)
        assert "Hoy, sábado 28 de noviembre · 1 película · 2 sesiones · 2 cines" in shown
        assert "Estrenos de la semana: del lun 23 nov a dom 29 nov" in shown
        assert "en todo el día" not in shown  # the whole day holds nothing else that is a release
        assert [tag_of(row) for row in rows_of(view)] == ["Estreno · vie 27 nov"]

        late = [*RELEASE_SESSIONS, record("Nueva", "Filmoteca València", TODAY_ISO, "23:30", release_date=FRIDAY)]
        shown = texts(cinema_tab.results_view(late, TODAY_ISO, NOW, releases=True))
        assert "Hoy, sábado 28 de noviembre · 1 película · 2 sesiones · 2 cines" in shown
        assert "De 18:40 a 21:40 · en todo el día: 1 película y 3 sesiones" in shown  # counted among the releases, not among the films of the day

    def test_when_nothing_in_the_list_is_a_release_of_the_week_the_list_says_why_and_what_unticking_shows(self):
        undated = texts(cinema_tab.results_view(SESSIONS, TODAY_ISO, NOW, window=cinema_tab.DAY, releases=True))
        assert "Ninguna fuente publica la fecha de estreno de las películas de esta lista." in undated
        assert "Sin fecha de estreno no hay estreno que mostrar · desmarca «Estrenos de la semana» para verlas: 5 películas · 6 sesiones · 3 cines." in undated

        last_weeks = [record("Vieja", "Cine Tívoli", TODAY_ISO, "19:00", release_date=LAST_FRIDAY), record("Sin fecha", "Cines Babel", TODAY_ISO, "20:00")]
        old = texts(cinema_tab.results_view(last_weeks, TODAY_ISO, NOW, releases=True))
        assert "Estrenos de la semana: del lun 23 nov a dom 29 nov" in old  # the week is said once, over the list
        assert "Ninguna película de esta lista se estrena esta semana." in old
        assert "Casi todos los estrenos llegan el viernes · desmarca «Estrenos de la semana» para verlas: 2 películas · 2 sesiones · 2 cines." in old
        assert "Vieja" not in old and NO_MATCH not in old  # the day has sessions: they are there, only not under the box

        one_cinema = texts(cinema_tab.results_view(last_weeks, TODAY_ISO, NOW, cinema="Cines Babel", releases=True))
        assert "para verlas: 1 película · 1 sesión · 1 cine." in one_cinema  # what the filters leave, not the whole day

    def test_through_the_callback_the_box_lists_the_releases_and_holds_its_value_from_day_to_day(self, release_dir):
        app = _app()

        shown = call(app, changed=RELEASES_CHANGED, releases=True)
        assert "Hoy, sábado 28 de noviembre · 1 película · 2 sesiones · 2 cines" in shown and "Estrenos de la semana: del lun 23 nov a dom 29 nov" in shown
        assert "Estreno · vie 27 nov" in shown and "Vieja" not in shown and "Sin fecha" not in shown and "A medias" not in shown
        drawn = redraw(app, changed=RELEASES_CHANGED, releases=True)
        assert (props_of(drawn, "cinema-releases")["value"], props_of(drawn, "cinema-releases")["label"]) == (True, "Estrenos de la semana")
        assert props_of(drawn, "cinema-window")["value"] == "soon"  # the box is not the day: the window stays what it was

        shown = call(app, day=TOMORROW, releases=True)
        assert "Mañana, domingo 29 de noviembre · 1 película · 1 sesión · 1 cine" in shown and "Nueva" in shown
        assert props_of(redraw(app, day=TOMORROW, releases=True), "cinema-releases")["value"] is True  # a filter holds from one day to the next
        assert cinema_tab.day_changed(RELEASES_CHANGED) is False

        shown = call(app, changed=RELEASES_CHANGED, releases=False)
        assert "Hoy, sábado 28 de noviembre · 4 películas · 5 sesiones · 2 cines" in shown and "Estreno · vie 27 nov" in shown and "semana" not in shown
        assert NO_MATCH in call(app, day="2027-01-01", releases=True)


# --- the view of the sessions, without a browser ---


class TestWindow:
    def test_the_window_of_a_view(self):
        for asked in ("soon", "day", None):
            assert cinema_tab.window_of(TODAY_ISO, NOW, asked) == (cinema_tab.SOON if asked == "soon" else cinema_tab.DAY)
            assert cinema_tab.window_of(TODAY_ISO, NOW, asked, day_changed=True) == cinema_tab.SOON  # a change of day starts today on the window
        assert cinema_tab.window_of(TOMORROW, NOW, "soon") == cinema_tab.DAY
        assert cinema_tab.window_of("no es un día", NOW, "soon") == cinema_tab.DAY

    def test_what_set_the_callback_off_tells_a_change_of_day_from_a_change_of_window(self):
        assert cinema_tab.day_changed(DAY_CHANGED) is True
        assert cinema_tab.day_changed(WINDOW_CHANGED) is False
        assert cinema_tab.day_changed([*DAY_CHANGED, "cinema-cinema-filter.value"]) is False  # the day came with something else: not a plain change of day
        assert cinema_tab.day_changed([]) is False
        assert cinema_tab.day_changed(["."]) is False  # what Dash reports for a call on load

    def test_the_window_keeps_the_sessions_that_start_in_the_next_three_hours(self):
        sessions = [record("A", "Cine Tívoli", TODAY_ISO, "18:39"), record("B", "Cine Tívoli", TODAY_ISO, "18:40"), record("C", "Cine Tívoli", TODAY_ISO, "21:39"), record("D", "Cine Tívoli", TODAY_ISO, "21:40"), record("E", "Cine Tívoli", TODAY_ISO, "sin hora")]

        assert [session["title"] for session in cinema_tab.select_window(sessions, TODAY, NOW)] == ["B", "C"]
        assert cinema_tab.select_window(sessions, TODAY, NOW, cinema_tab.DAY) == sessions
        assert cinema_tab.window_label(NOW) == "18:40 a 21:40"
        assert cinema_tab.window_label(NOW.replace(hour=9, minute=5)) == "09:05 a 12:05"


class TestSelection:
    def test_the_day_bar_starts_today_and_names_the_month_where_it_changes(self):
        spread = [record("Película", "Cine Tívoli", (TODAY + timedelta(days=offset)).isoformat(), "17:00") for offset in (-3, -1, 0, 1, 5)]
        spread.append(record("Otra", "Cines Babel", TODAY_ISO, "19:00"))
        assert cinema_tab.published_days(spread, TODAY) == [{"value": TODAY_ISO, "label": "Hoy · sáb 28 nov", "count": 2}, {"value": TOMORROW, "label": "Mañana · dom 29 nov", "count": 1}, {"value": "2026-12-03", "label": "jue 3 dic", "count": 1}]

        three_weeks = [record("Película", "Cine Tívoli", (TODAY + timedelta(days=offset)).isoformat(), "17:00") for offset in range(20)]
        assert [option["label"] for option in cinema_tab.published_days(three_weeks, TODAY)] == ["Hoy · sáb 28 nov", "Mañana · dom 29 nov", "lun 30", "mar 1 dic", "mié 2", "jue 3", "vie 4", "sáb 5", "dom 6", "lun 7", "mar 8", "mié 9", "jue 10", "vie 11", "sáb 12", "dom 13", "lun 14", "mar 15", "mié 16", "jue 17"]

        month_turn = [record("A", "Cine Tívoli", day, "17:00") for day in ("2026-11-30", "2026-12-01", "2026-12-02")]
        assert [option["label"] for option in cinema_tab.published_days(month_turn, date(2026, 11, 30))] == ["Hoy · lun 30 nov", "Mañana · mar 1 dic", "mié 2"]
        assert cinema_tab.published_days([], TODAY) == []

    def test_films_go_by_their_next_start_and_inside_a_film_the_sessions_that_started_come_last(self):
        sessions = [
            record("Una", "Cine Tívoli", TODAY_ISO, "20:00"),
            record("Otra", "Cines Babel", TODAY_ISO, "19:00", version="VOSE"),
            record("otra", "Cine Tívoli", TODAY_ISO, "23:00"),
            record("OTRA", "Kinépolis Valencia", TODAY_ISO, "17:00"),
            record("Pasada", "Cines Babel", TODAY_ISO, "16:00"),
            record("Zz sin hora", "Cine Tívoli", TODAY_ISO, ""),
        ]
        films = cinema_tab.group_by_film(sessions, TODAY, NOW)

        assert [film.title for film in films] == ["Otra", "Una", "Pasada", "Zz sin hora"]  # by the next start, then the films with nothing left to start by title; among equal spellings the first in the list
        assert [film.next_start for film in films[:2]] == [datetime(2026, 11, 28, 19, 0, tzinfo=NOW.tzinfo), datetime(2026, 11, 28, 20, 0, tzinfo=NOW.tzinfo)]
        assert all(film.next_start is None for film in films[2:])  # nothing left to start: last, by title, a session without an hour with them
        otra = films[0]
        assert [(record["cinema"], record["time"]) for record in otra.records] == [("Cines Babel", "19:00"), ("Cine Tívoli", "23:00"), ("Kinépolis Valencia", "17:00")]  # by time, the ones that started last
        assert [(cinema, [record["time"] for record in records]) for cinema, records in otra.cinemas] == [("Cines Babel", ["19:00"]), ("Cine Tívoli", ["23:00"]), ("Kinépolis Valencia", ["17:00"])]  # a cinema with nothing left to start last
        assert [label for label, _ in cinema_tab.showtimes(otra)] == ["19:00 · VOSE", "23:00", "17:00"]

        # The title most sessions use wins over the one the list meets first.
        spelled = [record("EL GATO", "Cine Tívoli", TODAY_ISO, "19:00"), record("El gato", "Cine Tívoli", TODAY_ISO, "20:00"), record("el gato", "Cines Babel", TODAY_ISO, "21:00"), record("el gato", "Cines Babel", TODAY_ISO, "22:00")]
        (film,) = cinema_tab.group_by_film(spelled, TODAY, NOW)
        assert film.title == "el gato" and [cinema for cinema, _ in film.cinemas] == ["Cine Tívoli", "Cines Babel"]

    def test_a_start_time_is_one_per_time_version_and_format(self):
        sessions = [record("A", "Cine Tívoli", TODAY_ISO, "19:20"), record("A", "Cines Babel", TODAY_ISO, "19:20"), record("A", "Cine Tívoli", TODAY_ISO, "19:20", version="VOSE"), record("A", "Cine Tívoli", TODAY_ISO, "19:20", format="3D")]
        times = cinema_tab.showtimes(cinema_tab.group_by_film(sessions, TODAY, NOW)[0])

        assert [label for label, _ in times] == ["19:20", "19:20 · 3D", "19:20 · VOSE"]
        assert [len(records) for _, records in times] == [2, 1, 1]

    def test_counts_use_the_right_words(self):
        one = [record("A", "Cine Tívoli", TODAY_ISO, "17:00")]
        assert cinema_tab.counts_line(one) == "1 película · 1 sesión · 1 cine"
        assert cinema_tab.counts_line(SESSIONS) == "7 películas · 10 sesiones · 4 cines"
        assert cinema_tab.counts_line([]) == "0 películas · 0 sesiones · 0 cines"

    def test_how_the_selected_day_reads_over_the_list(self):
        assert cinema_tab.day_heading(date(2026, 11, 28), TODAY) == "Hoy, sábado 28 de noviembre"
        assert cinema_tab.day_heading(date(2026, 11, 29), TODAY) == "Mañana, domingo 29 de noviembre"
        assert cinema_tab.day_heading(date(2026, 12, 1), TODAY) == "martes 1 de diciembre"
        assert cinema_tab.day_heading(date(2027, 1, 6), TODAY) == "miércoles 6 de enero"

    def test_versions_come_in_reading_order_without_the_unlabelled_one(self):
        assert cinema_tab.version_options(SESSIONS) == [{"label": "Todas las versiones", "value": "all"}, {"label": "VOSE · 4", "value": "VOSE"}, {"label": "DOB · 1", "value": "DOB"}]

        mixed = [record("A", "Cine Tívoli", TODAY_ISO, "17:00", version=version) for version in ("DOB", "VO", "VOS", "VOSE", "")]
        assert [option["value"] for option in cinema_tab.version_options(mixed)] == ["all", "VOSE", "VOS", "VO", "DOB"]

    def test_select_keeps_the_day_and_both_filters(self):
        assert [session["time"] for session in cinema_tab.select_sessions(SESSIONS, TODAY_ISO)] == ["17:00", "19:30", "16:00", "12:00", "19:20", "15:00"]
        assert [session["time"] for session in cinema_tab.select_sessions(SESSIONS, TODAY_ISO, cinema="Cines Babel", version="VOSE")] == ["16:00"]
        assert cinema_tab.select_sessions(SESSIONS, TODAY_ISO, cinema="Ninguno") == []

    def test_a_cinema_without_a_city_reads_as_its_name(self):
        sessions = [{"title": "A", "cinema": "Cine Raro", "date": TODAY_ISO, "time": "17:00", "city": ""}, {"title": "B", "cinema": "Cine Tívoli", "date": TODAY_ISO, "time": "17:00", "city": "Burjassot"}]
        assert cinema_tab.cinema_options(sessions) == [{"label": "Todos los cines", "value": "all"}, {"label": "Cine Raro", "value": "Cine Raro"}, {"label": "Cine Tívoli · Burjassot", "value": "Cine Tívoli"}]

    def test_the_repositories_keep_only_what_says_what_where_and_when(self, tmp_path):
        sessions = cinema_tab.CinemaSessionsRepository(tmp_path / SESSIONS_FILE)
        keep = {"title": "A", "cinema": "Cine Tívoli", "date": TODAY_ISO, "time": "17:00"}
        assert sessions.transform_data([keep, {**keep, "time": ""}, {**keep, "cinema": None}, "x", None]) == [keep]
        assert sessions.transform_data({"title": "A"}) == []

        status = cinema_tab.CinemaStatusRepository(tmp_path / STATUS_FILE)
        assert status.transform_data({"generated_at": "x"}) == {"generated_at": "x"}
        assert status.transform_data([1]) == {}


# --- the tab in the dashboard ---


class TestWiring:
    def test_the_tab_sits_after_valencia_events_and_is_drawn_lazily_with_its_callback(self):
        from src.web.dashboard import app as dashboard_app

        assert dashboard_app._TAB_RENDERERS["tab-cinema"] is cinema_tab.render_cinema_tab
        layout = dashboard_app.app.layout
        nav = next(component for component in walk(layout() if callable(layout) else layout) if isinstance(component, dbc.Tabs) and any(getattr(tab, "tab_id", None) == "tab-cinema" for tab in component.children))
        tab_ids = [tab.tab_id for tab in nav.children]
        assert tab_ids[tab_ids.index("tab-cinema") - 1] == "tab-valencia"
        assert next(tab for tab in nav.children if tab.tab_id == "tab-cinema").label == "🎬 Cine"
        callback = next(cb for cb in dashboard_app.app._callback_list if cb["output"] == "cinema-results.children")
        assert callback["prevent_initial_call"] is True
