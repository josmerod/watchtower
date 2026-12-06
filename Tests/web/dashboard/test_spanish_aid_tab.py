"""The «Ayudas Públicas» tab: what it shows over the portal files, how it filters, and the one callback that drives it."""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import html

from src.etl.spanish_public_aid import _portal_base
from src.models.spanish_public_aid import BDNS_ATTRIBUTION, BDNS_LEGAL_NOTICE_URL, AidTerritory
from src.web.dashboard.components import spanish_public_aid_tab as tab

TODAY = date(2026, 12, 1)
CALL, GRANT, ALL, OPEN = tab.CALL, tab.GRANT, tab.ALL, tab.OPEN_VALUE
STATE, BDNS_VALENCIA, PORTAL_VALENCIA, BURJASSOT, GODELLA, GVA, LABORA = (
    "BDNS · Administración del Estado",
    "BDNS · Ajuntament de València",
    "Portal de Subvencions · Ajuntament de València",
    "Ajuntament de Burjassot · Subvenciones (BDNS)",
    "Ajuntament de Godella · Subvenciones",
    "GVA Oberta · Subvenciones concedidas",
    "LABORA · Ayudas de fomento del empleo",
)


def _r(title: str, *, kind: str = CALL, territory: AidTerritory = AidTerritory.ESPANA, source: str = STATE, **fields) -> dict:
    """A record as the ETLs write it: every model field, dates as ISO text."""
    return _portal_base.new_record(title=title, kind=kind, territory=territory.value, source_name=source, **fields)


# Ten records whose titles start with different letters, so an expected order reads "JABHCD".
AIDS = [
    _r(
        "Alquiler Burjassot",
        territory=AidTerritory.BURJASSOT,
        source=BURJASSOT,
        open_for_applications=True,
        deadline_date="2026-12-20",
        registered_date="2026-10-01",
        bdns_id="1",
        url="https://example.test/burjassot/1",
        organizing_body="Ajuntament de Burjassot",
        region="Burjassot",
        amount=30000,
    ),
    _r(
        "Becas València",
        territory=AidTerritory.VALENCIA,
        source=BDNS_VALENCIA,
        open_for_applications=True,
        open_ended=True,
        deadline_date=None,
        registered_date="2026-11-02",
        bdns_id="2",
        url="https://example.test/valencia/2",
        organizing_body="Ajuntament de València",
    ),
    _r(
        "Culturales València",
        territory=AidTerritory.VALENCIA,
        source=PORTAL_VALENCIA,
        status="En tramitación",
        open_for_applications=None,
        registered_date="2026-11-20",
        organizing_body="Ajuntament de València · Regidoria de Cultura",
        summary="Ayudas a las entidades culturales del distrito de Ruzafa para la temporada 2027.",
    ),
    _r("Deporte Godella", territory=AidTerritory.GODELLA, source=GODELLA, open_for_applications=False, deadline_date="2026-11-10", registered_date="2026-09-15", organizing_body="Ajuntament de Godella"),
    _r(
        "Els Veïns de Godella",
        kind=GRANT,
        territory=AidTerritory.GODELLA,
        source=GODELLA,
        status="Subvención y entrega dineraria sin contraprestación",
        concession_date="2026-11-25",
        amount=2400.76,
        beneficiary="Associació de Veïns de Godella",
        beneficiary_id="G12345678",
        organizing_body="Ajuntament de Godella",
        region="Godella",
        url="https://example.test/godella/5",
    ),
    _r(
        "Fomento GVA",
        kind=GRANT,
        territory=AidTerritory.COMUNITAT_VALENCIANA,
        source=GVA,
        status="Concurrencia",
        concession_date="2026-10-30",
        amount=None,
        beneficiary="Comunitat Valenciana",
        bdns_id="77",
        region="Comunitat Valenciana",
    ),
    _r(
        "Guardia Civil",
        kind=GRANT,
        source=STATE,
        status="Directa",
        concession_date="2026-11-28",
        amount=200000,
        beneficiary="Ministerio del Interior",
        beneficiary_id="S2814001D",
        bdns_id="945600",
        organizing_body="Ministerio del Interior",
        region="ES - ESPAÑA",
    ),
    _r("Hogar LABORA", territory=AidTerritory.COMUNITAT_VALENCIANA, source=LABORA, status="Plazo de solicitud ABIERTO", open_for_applications=True, deadline_date=None, organizing_body="LABORA"),
    _r("Illa Burjassot", kind=GRANT, territory=AidTerritory.BURJASSOT, source=BURJASSOT, status=None, concession_date=None, amount=None, beneficiary="Falla Illa de Burjassot"),
    _r(
        "Justicia",
        open_for_applications=True,
        deadline_date="2026-12-03",
        registered_date="2026-11-30",
        bdns_id="945631",
        organizing_body="Ministerio de Justicia",
        region="ES - ESPAÑA",
        url="https://example.test/estado/945631",
        amount=None,
    ),
]
BY_LETTER = {record["title"][0]: record for record in AIDS}
EXTRAS = [_r(f"Extra {index}", kind=GRANT, concession_date=None) for index in range(30)]
WITH_DATA = ("espana_convocatorias", "gva_oberta", "labora")
LOAD = tab.load_aid_records  # before the autouse fixture stands in for it


def _status() -> dict[str, dict]:
    """How ``load_aid_records`` reports the eight files when only ``WITH_DATA`` have records."""
    return {
        key: {
            "name": entry["name"],
            "path": entry["path"],
            "count": 3 if key in WITH_DATA else 0,
            "updated": datetime(2026, 12, 1, 2, 11) if key in WITH_DATA else None,
            "error": None if key in WITH_DATA else "sin archivo todavía",
        }
        for key, entry in tab.AID_FILES.items()
    }


def _names(keys: str) -> list[str]:
    """The titles of the records ``keys`` names by their first letter, in that order."""
    return [BY_LETTER[key]["title"] for key in keys]


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tab, "load_aid_records", lambda force_refresh=False: ([dict(record) for record in AIDS], _status()))
    monkeypatch.setattr(tab, "_today", lambda: TODAY)


# --- reading a rendered tree -------------------------------------------------------------------------


def _typed(node):
    """``(type, props)`` of every component in a tree, in document order; a tree as Dash serialized it in an answer goes the same way."""
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _typed(item)
    elif hasattr(node, "to_plotly_json"):
        yield from _typed(node.to_plotly_json())
    elif isinstance(node, dict) and "props" in node:
        yield node.get("type"), node["props"]
        yield from _typed(node["props"])
    elif isinstance(node, dict):
        yield from _typed(node.get("children"))


def _walk(node) -> list[dict]:
    return [props for _kind, props in _typed(node)]


def _flat(node) -> list[str]:
    """Every text a component tree shows, the labels of its options included, in document order."""
    if hasattr(node, "to_plotly_json"):
        return _flat(node.to_plotly_json()["props"])
    if isinstance(node, dict):
        return [text for key in ("props", "children", "options", "label") for text in _flat(node.get(key))]
    if isinstance(node, (list, tuple)):
        return [text for item in node for text in _flat(item)]
    if isinstance(node, bool) or node is None:
        return []
    return [str(node)]


def _texts(node) -> str:
    return " | ".join(_flat(node))


def _ids(node) -> list[str]:
    return [props["id"] for props in _walk(node) if isinstance(props.get("id"), str)]


def _find(node, comp_id: str) -> dict | None:
    """The props of the component ``comp_id``."""
    return next((props for props in _walk(node) if props.get("id") == comp_id), None)


def _props_of(component) -> dict:
    """The props of a component, live in a tree or as Dash serialized it in an answer."""
    return component.to_plotly_json()["props"] if hasattr(component, "to_plotly_json") else component["props"]


def _cell(row: dict, index: int) -> dict:
    """The props of the ``index``-th cell of a row."""
    return _props_of(row["children"][index])


def _is_aid_row(props: dict) -> bool:
    try:
        return _props_of(_cell(props, 0)["children"]).get("className") == "wt-aid"
    except (KeyError, TypeError, IndexError):
        return False


def _rows(results) -> list[dict]:
    """The props of the table rows that list an aid (not the header), in order."""
    return [props for kind, props in _typed(results) if kind == "Tr" and _is_aid_row(props)]


def _first_cell(row: dict) -> dict:
    """The props of the ``wt-aid`` div of a row: the title, then the lines under it."""
    return _props_of(_cell(row, 0)["children"])


def _title(row: dict) -> str:
    """The title of a row: the first line of its first cell."""
    return "".join(_flat(_first_cell(row)["children"][0]))


def _listed(results) -> list[str]:
    return [_title(row) for row in _rows(results)]


def _cells(row: dict) -> list[str]:
    """The text of each cell of a row."""
    return ["".join(_flat(_cell(row, index)["children"])) for index in range(len(row["children"]))]


def _row(results, key: str) -> dict:
    return next(row for row in _rows(results) if _title(row) == BY_LETTER[key]["title"])


def _cards(layout) -> list[tuple[str, str]]:
    """``(value, label)`` of every stat card."""
    texts = [_flat(props["children"])[0] for props in _walk(layout) if props.get("className") in ("card-title mb-0", "card-text text-muted small mb-0")]
    return list(zip(texts[0::2], texts[1::2], strict=True))


def _options(layout, comp_id: str) -> list[tuple[str, object]]:
    return [(option["label"], option["value"]) for option in _find(layout, comp_id)["options"]]


CONTROLS = (
    tab.SEARCH_ID,
    tab.SEARCH_CLEAR_ID,
    tab.TERRITORY_ID,
    tab.KIND_ID,
    tab.SOURCE_ID,
    tab.OPEN_ID,
    tab.PER_PAGE_ID,
    tab.CLEAR_ID,
    tab.REFRESH_ID,
    tab.RESULTS_ID,
    tab.PAGER_ID,
    tab.PREV_ID,
    tab.NEXT_ID,
    tab.PAGE_STORE_ID,
)


# --- the layout --------------------------------------------------------------------------------------


def test_the_layout_has_every_control_and_its_labels_are_spanish() -> None:
    layout = tab.render_spanish_public_aid_tab()

    ids = _ids(layout)
    for comp_id in CONTROLS:
        assert comp_id in ids, comp_id
    texts = _texts(layout)
    for label in (
        "Ayudas Públicas",
        "Territorio",
        "Tipo",
        "Por página",
        "Buscar",
        "Fuente",
        "Solo convocatorias abiertas",
        "Limpiar filtros",
        "Actualizar datos",
        "Convocatorias abiertas",
        "Subvenciones concedidas",
        "Importe concedido",
        "Portales con datos",
    ):
        assert label in texts, label
    assert _find(layout, tab.SEARCH_ID)["placeholder"] == "Título, organismo, beneficiario, finalidad… (vale sin tildes)"
    for header in ("Ayuda", "Tipo", "Estado", "Fecha", "Cuantía", "Territorio", "Fuente"):
        assert header in texts, header
    assert [label for label, _ in _options(layout, tab.KIND_ID)] == ["Todas", "Convocatorias", "Subvenciones concedidas"]
    assert [label for label, _ in _options(layout, tab.PER_PAGE_ID)] == ["25", "50", "100"]
    assert _find(layout, tab.OPEN_ID)["options"] == [{"label": "Solo convocatorias abiertas", "value": OPEN}]


def test_the_territory_options_go_local_to_state_with_their_count() -> None:
    layout = tab.render_spanish_public_aid_tab()

    assert _options(layout, tab.TERRITORY_ID) == [
        ("Todos los territorios", ALL),
        ("Burjassot (2)", "burjassot"),
        ("València (2)", "valencia"),
        ("Godella (2)", "godella"),
        ("Comunitat Valenciana (2)", "comunidad_valenciana"),
        ("España (2)", "espana"),
    ]


def test_the_source_options_carry_their_count_and_start_with_the_fullest() -> None:
    options = _options(tab.render_spanish_public_aid_tab(), tab.SOURCE_ID)

    assert options[:4] == [
        ("Todas las fuentes", ALL),
        ("Ajuntament de Burjassot · Subvenciones (BDNS) (2)", BURJASSOT),
        ("Ajuntament de Godella · Subvenciones (2)", GODELLA),
        ("BDNS · Administración del Estado (2)", STATE),
    ]
    assert [value for _, value in options[4:]] == [BDNS_VALENCIA, GVA, LABORA, PORTAL_VALENCIA]
    assert all(label.endswith("(1)") for label, _ in options[4:])


def test_the_default_view_lists_the_open_calls_first_and_the_grants_after() -> None:
    layout = tab.render_spanish_public_aid_tab()

    # J and A are open with a deadline, nearest first; B and H are open without one; C's state is unknown; D is closed;
    # then the grants by concession date, and the undated one last.
    assert _listed(_find(layout, tab.RESULTS_ID)["children"]) == _names("JABHCDGEFI")
    assert _find(layout, tab.CONTROLS_ID)["hidden"] is False
    assert _find(layout, tab.PAGER_ID)["hidden"] is False
    assert _flat(_find(layout, tab.PAGER_ID)["children"])[1] == "Mostrando 1–10 de 10 · Página 1 de 1"


def test_the_stat_cards_count_over_every_record() -> None:
    assert _cards(tab.render_spanish_public_aid_tab()) == [("4", "Convocatorias abiertas"), ("4", "Subvenciones concedidas"), ("202.400,76 €", "Importe concedido"), ("3 de 8", "Portales con datos")]


@pytest.mark.parametrize(
    ("key", "kind", "status", "day"),
    [
        ("A", "Convocatoria", "Abierta", "Fin de plazo 20/12/2026 · quedan 19 días"),
        ("J", "Convocatoria", "Abierta", "Fin de plazo 03/12/2026 · quedan 2 días"),
        ("B", "Convocatoria", "Abierta sin plazo", "Sin plazo (solicitable indefinidamente)"),
        ("H", "Convocatoria", "Abierta", "Sin fecha de plazo"),
        ("C", "Convocatoria", "En tramitación", "Sin fecha de plazo"),
        ("D", "Convocatoria", "Cerrada", "Cerrada el 10/11/2026"),
        ("E", "Subvención", "Concedida", "Concedida el 25/11/2026"),
        ("F", "Subvención", "Concurrencia competitiva", "Concedida el 30/10/2026"),
        ("G", "Subvención", "Concesión directa", "Concedida el 28/11/2026"),
        ("I", "Subvención", "Concedida", "Sin fecha de concesión"),
    ],
)
def test_what_the_cells_say(key: str, kind: str, status: str, day: str) -> None:
    cells = _cells(_row(tab.build_aids_table(AIDS), key))

    assert cells[1] == kind
    assert cells[2] == status
    assert cells[3].startswith(day), cells[3]
    assert cells[5] == tab.AidTerritory(BY_LETTER[key]["territory"]).label


def test_the_cells_carry_amount_territory_source_and_the_link_to_the_official_page() -> None:
    table = tab.build_aids_table(AIDS)

    grant = _cells(_row(table, "E"))
    assert grant[0].startswith("Els Veïns de Godella") and "G12345678 · Associació de Veïns de Godella" in grant[0] and "Ajuntament de Godella" in grant[0]
    assert grant[4] == "2.400,76 €" and grant[6] == f"{GODELLA}"
    link = next(props for props in _walk(_row(table, "E")) if props.get("href") == "https://example.test/godella/5")
    assert link["target"] == "_blank" and "noopener" in link["rel"]
    call = _cells(_row(table, "A"))
    assert call[4] == "30.000 €" and call[6] == f"{BURJASSOT}BDNS 1"
    assert call[0].endswith("Ajuntament de BurjassotBurjassot")  # the body, then the place
    assert _cells(_row(table, "G"))[4] == "200.000 €" and _cells(_row(table, "G"))[6] == f"{STATE}BDNS 945600"
    assert _cells(_row(table, "F"))[4] == "—" and _cells(_row(table, "I"))[4] == "—"  # no amount published: a dash, never a guess
    assert _cells(_row(table, "C"))[0].count("Culturales València") == 1  # the place is not repeated when it is the body


def test_the_purpose_is_the_tooltip_of_the_first_cell() -> None:
    row = _row(tab.build_aids_table(AIDS), "C")

    assert _first_cell(row)["title"] == "Ayudas a las entidades culturales del distrito de Ruzafa para la temporada 2027."
    assert _first_cell(_row(tab.build_aids_table(AIDS), "D"))["title"] is None  # nothing published: no empty tooltip


def test_a_deadline_that_is_today_says_so_and_a_grant_keeps_its_registration_out() -> None:
    closing = tab.build_aids_table([_r("Cierra hoy", open_for_applications=True, deadline_date="2026-12-01", registered_date="2026-11-01")])

    assert _cells(_rows(closing)[0])[3] == "Fin de plazo 01/12/2026 · hoyRegistro 01/11/2026"


def test_a_call_whose_period_has_not_started_is_upcoming_not_closed() -> None:
    """«Próxima» is neither open nor closed: after the open calls and before the closed ones, never under the open-only switch (T-305).

    Until T-305 the tab showed such a call as «Cerrada» and sorted it with the closed ones.
    """
    first = _r("Fomento del Empleo", status="Próxima", open_for_applications=False, opening_date="2027-01-19", deadline_date="2027-02-09", registered_date="2026-11-30")
    second = _r("Otra futura", status="Próxima", open_for_applications=False, opening_date="2027-03-01", deadline_date="2027-03-31")
    closed = _r("Ya cerrada", status="Cerrada", open_for_applications=False, deadline_date="2026-11-10")
    open_ = _r("Todavía abierta", status="Abierta", open_for_applications=True, deadline_date="2026-12-20")
    records = [closed, second, open_, first]

    ordered = tab.sort_records(records)
    assert [record["title"] for record in ordered] == ["Todavía abierta", "Fomento del Empleo", "Otra futura", "Ya cerrada"]  # the nearest opening first
    assert records[0]["title"] == "Ya cerrada"  # the input is left alone

    table = tab.build_aids_table(ordered, today=TODAY)
    assert [_cells(row)[2:4] for row in _rows(table)[1:3]] == [
        ["Próxima", "Abre el 19/01/2027 · en 49 díasFin de plazo 09/02/2027Registro 30/11/2026"],
        ["Próxima", "Abre el 01/03/2027 · en 90 díasFin de plazo 31/03/2027"],
    ]
    assert _cells(_rows(table)[3])[2:4] == ["Cerrada", "Cerrada el 10/11/2026"]  # a closed call still reads as before
    assert tab.status_label(second) == ("Próxima", "info")
    assert [record["title"] for record in tab.apply_filters(records, open_only=True)] == ["Todavía abierta"]

    # Today decides the date cell, as for every call: once the period has started the deadline counts down, although the badge keeps what the last run read.
    started = tab.build_aids_table([first], today=date(2027, 1, 25))
    assert _cells(_rows(started)[0])[2:4] == ["Próxima", "Fin de plazo 09/02/2027 · quedan 15 díasRegistro 30/11/2026"]


def test_one_day_reads_in_the_singular() -> None:
    """«en 1 día», «queda 1 día»: the public tab said «Abre el 03/12/2026 · en 1 días» for a call opening the next day (T-339)."""
    upcoming = _r("Abre mañana", status="Próxima", open_for_applications=False, opening_date="2026-12-02", deadline_date="2026-12-28")
    closing = _r("Cierra mañana", open_for_applications=True, deadline_date="2026-12-02")

    assert _cells(_rows(tab.build_aids_table([upcoming], today=TODAY))[0])[3] == "Abre el 02/12/2026 · en 1 díaFin de plazo 28/12/2026"
    assert _cells(_rows(tab.build_aids_table([closing], today=TODAY))[0])[3] == "Fin de plazo 02/12/2026 · queda 1 día"


def test_the_search_term_is_marked_in_the_title_and_the_beneficiary_without_accents() -> None:
    table = tab.build_aids_table([BY_LETTER["E"]], "veins")  # typed without the diaeresis

    marks = [props["children"] for kind, props in _typed(table) if kind == "Mark"]
    assert marks == ["Veïns", "Veïns"]
    assert _cells(_rows(table)[0])[0].startswith("Els Veïns de Godella")
    assert [props["children"] for kind, props in _typed(tab.build_aids_table([BY_LETTER["E"]], "nada")) if kind == "Mark"] == []


def test_the_footnote_names_bdns_and_the_portals_without_data() -> None:
    layout = tab.render_spanish_public_aid_tab()

    flat = _flat(layout)
    assert f"«{BDNS_ATTRIBUTION}»" in flat and "aviso legal" in flat
    assert any(props.get("href") == BDNS_LEGAL_NOTICE_URL for props in _walk(layout))
    silent = ", ".join(entry["name"] for key, entry in tab.AID_FILES.items() if key not in WITH_DATA)
    assert "Sin datos todavía de: " + silent + "." in flat
    assert any(text.startswith("Última actualización: 01/12/2026 02:11") for text in flat)
    assert any("run_all_etl.sh" in text for text in flat)


def test_the_footnote_shows_the_time_of_the_file_at_the_clock_of_the_machine() -> None:
    """The repository dates a file with its zone (UTC); the footnote shows it at the clock of the machine, as the days of the tab (T-390).

    Formatted as it came, the stamp of a file written at ten past two in the night of València said one eleven.
    """
    written = datetime(2026, 12, 1, 1, 11, tzinfo=UTC)
    status = {"labora": {"name": "Labora", "path": "x", "count": 1, "updated": written, "error": None}}

    shown = _flat(tab._footnote([], status))

    assert f"Última actualización: {written.astimezone():%d/%m/%Y %H:%M}. " in shown
    assert f"Última actualización: {written:%d/%m/%Y %H:%M}. " not in shown or written.utcoffset() == written.astimezone().utcoffset()


def test_without_records_the_tab_says_so_and_hides_the_filters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tab, "load_aid_records", lambda force_refresh=False: ([], _status()))
    layout = tab.render_spanish_public_aid_tab()

    texts = _texts(layout)
    assert "Todavía no hay datos de ayudas" in texts and "run_all_etl.sh" in texts
    assert _find(layout, tab.CONTROLS_ID)["hidden"] is True
    assert _find(layout, tab.PAGER_ID)["hidden"] is True
    for comp_id in CONTROLS:
        assert comp_id in _ids(layout), comp_id  # a callback whose Input is missing never runs
    assert BDNS_ATTRIBUTION not in texts


def test_the_layout_has_no_duplicate_ids() -> None:
    ids = _ids(tab.render_spanish_public_aid_tab())

    assert len(ids) == len(set(ids))


def test_the_search_box_sends_its_value_after_a_pause() -> None:
    layout = tab.render_spanish_public_aid_tab()

    assert _find(layout, tab.SEARCH_ID)["debounce"] == tab.DEBOUNCE_MS
    assert _find(layout, tab.SEARCH_CLEAR_ID)["children"] == "×"


# --- filters and order -------------------------------------------------------------------------------


def _under(**filters) -> set[str]:
    """What the filters let through among AIDS, as a set of titles."""
    return {record["title"] for record in tab.apply_filters(AIDS, **filters)}


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, "JABHCDGEFI"),
        ({"territory": "valencia"}, "BC"),
        ({"kind": CALL}, "JABHCD"),
        ({"kind": GRANT}, "GEFI"),
        ({"source": GODELLA}, "DE"),
        ({"open_only": True}, "JABH"),
        ({"term": "els associ"}, "E"),
        ({"term": "BDNS 77"}, "F"),
        ({"term": "interior"}, "G"),
        ({"territory": "godella", "kind": GRANT}, "E"),
        ({"territory": "valencia", "open_only": True}, "B"),
        ({"term": "ninos"}, ""),
    ],
)
def test_the_filters_narrow_the_list(filters: dict, expected: str) -> None:
    assert _under(**filters) == set(_names(expected))


def test_a_term_matches_without_accents_and_every_word_must_appear() -> None:
    assert _under(term="SUBVENCION") == set(_names("ACDEFI"))  # sources and statuses, accent-free
    assert _under(term="godella veins") == {_names("E")[0]}  # the title, both words
    assert tab.apply_filters(AIDS, term="godella fomento") == []  # each word is in a different record


def test_sorting_leaves_the_input_alone() -> None:
    before = [record["title"] for record in AIDS]

    ordered = tab.sort_records(AIDS)

    assert [record["title"] for record in AIDS] == before
    assert [record["title"] for record in ordered] == _names("JABHCDGEFI")
    assert all(left is right for left, right in zip(ordered, [BY_LETTER[key] for key in "JABHCDGEFI"], strict=True))


def test_a_call_the_portal_dates_in_no_way_says_when_it_was_first_seen() -> None:
    """València's «en tramitación» list publishes no date: the ETL dates the record by the day it first saw it (T-307).

    Until T-307 such calls could not be ordered and their cell said «Sin fecha de plazo» alone.
    """
    older = _r("Vista en noviembre", status="En tramitación", first_seen_date="2026-11-20")
    newer = _r("Vista ayer", status="En tramitación", first_seen_date="2026-12-01")
    registered = _r("Con registro", status="En tramitación", registered_date="2026-10-01")
    without = _r("Sin nada", status="En tramitación")
    records = [older, without, registered, newer]

    ordered = tab.sort_records(records)

    assert [record["title"] for record in ordered] == ["Vista ayer", "Vista en noviembre", "Con registro", "Sin nada"]  # the most recently seen first, the ones without a day last
    assert [_cells(row)[3] for row in _rows(tab.build_aids_table(ordered, today=TODAY))] == [
        "Sin fecha de plazoVista por primera vez el 01/12/2026",
        "Sin fecha de plazoVista por primera vez el 20/11/2026",
        "Sin fecha de plazoRegistro 01/10/2026",
        "Sin fecha de plazo",
    ]


def test_the_amounts_are_written_the_spanish_way() -> None:
    assert tab.format_amount(2400.76) == "2.400,76 €"
    assert tab.format_amount(200000) == "200.000 €"
    assert tab.format_amount(1234567.5) == "1.234.567,50 €"
    assert tab.format_amount(0) == "0 €"
    assert tab.format_amount(1500, "USD") == "1.500 $"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        # BDNS names the instrument of every grant; when it is only the kind again the badge says the state.
        ("Subvención y entrega dineraria sin contraprestación", "Concedida"),
        ("Concurrencia", "Concurrencia competitiva"),
        ("Directa", "Concesión directa"),
        ("Convenio de otra índole", "Convenio de otra índole"),
        ("", "Concedida"),
        (None, "Concedida"),
        ("x" * 40, "x" * 27 + "…"),
    ],
)
def test_a_grant_shows_what_the_source_adds_to_its_kind(status: str | None, expected: str) -> None:
    assert tab.status_label(_r("T", kind=GRANT, status=status))[0] == expected


# --- the files ---------------------------------------------------------------------------------------


def test_the_repository_reads_the_items_and_the_older_bare_list(tmp_path: Path) -> None:
    current = tmp_path / "spanish_public_aid_comunidad_valenciana_latest.json"
    current.write_text(json.dumps({"metadata": {"source": "GVA Oberta"}, "items": [_r("Nueva", kind=GRANT, territory=AidTerritory.COMUNITAT_VALENCIANA, concession_date="2026-11-01")]}), encoding="utf-8")
    # What the ETL of T-076 left: a bare list of calls in the BDNS search shape, without kind or territory
    older = tmp_path / "bdns_convocatorias_latest.json"
    older.write_text(
        json.dumps(
            [
                {
                    "bdns_id": "926783",
                    "title": "Antigua",
                    "amounts": {"total_budget": 2400.76, "currency": "EUR"},
                    "org": "DIPUTACIÓN PROVINCIAL DE LLEIDA",
                    "scope": "ES513 - Lleida",
                    "url": "https://example.test/926783",
                    "deadline_date": "2026-12-31",
                },
                {"title": "sin número ni importes"},
                "texto suelto",
            ]
        ),
        encoding="utf-8",
    )
    shapeless = tmp_path / "shapeless_latest.json"
    shapeless.write_text(json.dumps({"metadata": {}}), encoding="utf-8")

    records = tab.AidRecordsRepository("gva_oberta", current, AidTerritory.COMUNITAT_VALENCIANA.value).get()
    assert [record["title"] for record in records] == ["Nueva"] and records[0]["kind"] == GRANT
    (record,) = tab.AidRecordsRepository("espana_convocatorias", older, AidTerritory.ESPANA.value).get()
    assert record["kind"] == CALL and record["territory"] == "espana" and record["source_name"] == "BDNS"
    assert record["amount"] == 2400.76 and record["organizing_body"] == "DIPUTACIÓN PROVINCIAL DE LLEIDA" and record["region"] == "ES513 - Lleida" and record["title"] == "Antigua"
    assert tab.AidRecordsRepository("x", shapeless, AidTerritory.ESPANA.value).get() == []


def test_a_dead_file_never_empties_the_tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    good, broken = tmp_path / "good_latest.json", tmp_path / "broken_latest.json"
    good.write_text(json.dumps({"items": [AIDS[0]]}), encoding="utf-8")
    broken.write_text("{not json", encoding="utf-8")
    files = {
        "good": {"name": "Con datos", "path": good, "territory": "espana"},
        "broken": {"name": "Roto", "path": broken, "territory": "espana"},
        "missing": {"name": "Sin archivo", "path": tmp_path / "missing_latest.json", "territory": "espana"},
    }
    monkeypatch.setattr(tab, "load_aid_records", LOAD)  # the real reader, over the three files below
    monkeypatch.setattr(tab, "AID_FILES", files)
    monkeypatch.setattr(tab, "AID_REPOSITORIES", {key: tab.AidRecordsRepository(key, entry["path"], entry["territory"]) for key, entry in files.items()})

    records, status = tab.load_aid_records()

    assert [record["title"] for record in records] == [AIDS[0]["title"]] and records[0]["source_key"] == "good"
    assert status["good"] == {"name": "Con datos", "path": good, "count": 1, "updated": status["good"]["updated"], "error": None} and status["good"]["updated"] is not None
    assert status["broken"]["count"] == 0 and "Failed to read file" in status["broken"]["error"]
    assert status["missing"]["count"] == 0 and status["missing"]["error"] == "sin archivo todavía"


# --- the controller ----------------------------------------------------------------------------------

SEARCH_CLEAR, PREV, NEXT, CLEAR, REFRESH = tab.SEARCH_CLEAR_ID, tab.PREV_ID, tab.NEXT_ID, tab.CLEAR_ID, tab.REFRESH_ID
FILTERS = (tab.TERRITORY_ID, tab.KIND_ID, tab.SOURCE_ID, tab.OPEN_ID)
BUTTONS = (SEARCH_CLEAR, PREV, NEXT, CLEAR, REFRESH)


def entry(ident: str, prop: str, value) -> dict:
    return {"id": ident, "property": prop, "value": value}


def find(app, marker: str) -> dict:
    """The callback whose output spec contains ``marker``, as the app lists it for the renderer."""
    return next(cb for cb in app._callback_list if marker in cb["output"])


def call(app, cb, inputs, changed, states=None) -> dict:
    """POST the callback as the browser would and return the outputs it changed, by component id."""
    outputs = [dict(zip(("id", "property"), part.rsplit(".", 1), strict=True)) for part in cb["output"][2:-2].split("...")]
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
    app = dash.Dash("test-spanish-aid", external_stylesheets=[dbc.themes.BOOTSTRAP])
    app.layout = tab.render_spanish_public_aid_tab()
    tab.register_spanish_aid_callbacks(app)
    return app


def _drive(app: dash.Dash, *, controls: dict | None = None, per_page: int = 25, clicks: dict | None = None, page: int = 1, changed: str | None = None) -> dict:
    """Call the controller with the controls as they stand, woken by ``changed`` (an ``id.prop`` key).

    Without ``changed``, the browser reports the first control that differs from the opening state.
    """
    controls = {**tab.DEFAULT_CONTROLS, **(controls or {})}
    clicks = dict.fromkeys(BUTTONS) | (clicks or {})
    if changed is None:
        key = next((key for key, value in controls.items() if value != tab.DEFAULT_CONTROLS[key]), tab.TERRITORY_ID)
        changed = f"{key}.value"
    inputs = [entry(tab.SEARCH_ID, "value", controls[tab.SEARCH_ID]), entry(SEARCH_CLEAR, "n_clicks", clicks[SEARCH_CLEAR])]
    inputs += [entry(key, "value", controls[key]) for key in FILTERS]
    inputs += [entry(tab.PER_PAGE_ID, "value", per_page)] + [entry(button, "n_clicks", clicks[button]) for button in BUTTONS[1:]]
    return call(app, find(app, f"{tab.RESULTS_ID}.children"), inputs, [changed], [entry(tab.PAGE_STORE_ID, "data", page)])


def _table(answer: dict):
    return _prop(answer, tab.RESULTS_ID, "children")


def _count(answer: dict) -> str:
    """The line over the table: ``10 ayudas · 6 convocatorias (4 abiertas) · 4 subvenciones concedidas``."""
    return "".join(_flat(_table(answer)[0]))


def _pager(answer: dict) -> str:
    return _flat(_prop(answer, tab.PAGER_ID, "children"))[1]


def _buttons(pager) -> dict[str, dict]:
    return {props["id"]: props for props in _walk(pager) if props.get("id") in (PREV, NEXT)}


def _disabled(answer: dict) -> dict[str, bool]:
    return {name: button["disabled"] for name, button in _buttons(_prop(answer, tab.PAGER_ID, "children")).items()}


def test_one_callback_drives_the_tab_and_waits_for_the_user() -> None:
    app = _app()

    assert len(app._callback_list) == 1
    callback = app._callback_list[0]
    assert set(tab.DEFAULT_CONTROLS) | {tab.PER_PAGE_ID, *BUTTONS} <= {spec["id"] for spec in callback["inputs"]}
    assert [spec["id"] for spec in callback["state"]] == [tab.PAGE_STORE_ID]
    inputs = (
        [entry(tab.SEARCH_ID, "value", ""), entry(tab.SEARCH_CLEAR_ID, "n_clicks", None)]
        + [entry(key, "value", tab.DEFAULT_CONTROLS[key]) for key in FILTERS]
        + [entry(tab.PER_PAGE_ID, "value", 25)]
        + [entry(button, "n_clicks", None) for button in BUTTONS[1:]]
    )
    assert call(app, callback, inputs, [], [entry(tab.PAGE_STORE_ID, "data", 1)]) == {}  # nothing was clicked: not a user action


@pytest.mark.parametrize(
    ("controls", "expected"),
    [
        ({}, "JABHCDGEFI"),
        ({tab.TERRITORY_ID: "valencia"}, "BC"),
        ({tab.TERRITORY_ID: "espana"}, "JG"),
        ({tab.KIND_ID: CALL}, "JABHCD"),
        ({tab.KIND_ID: GRANT}, "GEFI"),
        ({tab.SOURCE_ID: GODELLA}, "DE"),
        ({tab.OPEN_ID: [OPEN]}, "JABH"),
        ({tab.SEARCH_ID: "els associ"}, "E"),
        ({tab.TERRITORY_ID: "godella", tab.KIND_ID: GRANT}, "E"),
        ({tab.TERRITORY_ID: "valencia", tab.OPEN_ID: [OPEN]}, "B"),
    ],
)
def test_the_controller_rebuilds_the_table_for_each_filter(controls: dict, expected: str) -> None:
    answer = _drive(_app(), controls=controls)

    assert _listed(_table(answer)) == _names(expected), (controls, _texts(_table(answer))[:400])


def test_the_counts_follow_the_filters() -> None:
    app = _app()

    assert _count(_drive(app)) == "10 ayudas · 6 convocatorias (4 abiertas) · 4 subvenciones concedidas"
    assert _count(_drive(app, controls={tab.TERRITORY_ID: "valencia"})) == "2 ayudas · 2 convocatorias (1 abierta) · 0 subvenciones concedidas"
    assert _count(_drive(app, controls={tab.SEARCH_ID: "els associ"})) == "1 ayuda · 0 convocatorias (0 abiertas) · 1 subvención concedida que coincide con «els associ»"
    assert _count(_drive(app, controls={tab.KIND_ID: GRANT})) == "4 ayudas · 0 convocatorias (0 abiertas) · 4 subvenciones concedidas"
    assert _pager(_drive(app)) == "Mostrando 1–10 de 10 · Página 1 de 1"


def test_a_filter_change_goes_back_to_the_first_page_and_leaves_the_controls_alone() -> None:
    answer = _drive(_app(), controls={tab.TERRITORY_ID: "valencia", tab.KIND_ID: CALL}, page=4)

    assert _listed(_table(answer)) == _names("BC")
    assert answer[tab.PAGE_STORE_ID] == {"data": 1}
    for comp_id in (tab.SEARCH_ID, *FILTERS):
        assert comp_id not in answer, comp_id  # the browser already holds what the user chose


def test_limpiar_filtros_sets_the_controls_back_and_shows_everything_again() -> None:
    answer = _drive(_app(), controls={tab.SEARCH_ID: "becas", tab.TERRITORY_ID: "valencia", tab.OPEN_ID: [OPEN]}, clicks={CLEAR: 1}, changed=f"{CLEAR}.n_clicks")

    assert _listed(_table(answer)) == _names("JABHCDGEFI")
    assert (
        answer[tab.SEARCH_ID] == {"value": ""}
        and answer[tab.TERRITORY_ID] == {"value": ALL}
        and answer[tab.KIND_ID] == {"value": ALL}
        and answer[tab.SOURCE_ID] == {"value": ALL}
        and answer[tab.OPEN_ID] == {"value": []}
    )
    assert answer[tab.PAGE_STORE_ID] == {"data": 1}
    assert _drive(_app(), changed=f"{CLEAR}.n_clicks") == {}  # the button shown, not clicked


def test_the_x_of_the_search_box_empties_the_term_and_nothing_else() -> None:
    answer = _drive(_app(), controls={tab.SEARCH_ID: "becas", tab.TERRITORY_ID: "valencia"}, clicks={SEARCH_CLEAR: 1}, changed=f"{SEARCH_CLEAR}.n_clicks")

    assert _listed(_table(answer)) == _names("BC")
    assert answer[tab.SEARCH_ID] == {"value": ""}
    for comp_id in FILTERS:
        assert comp_id not in answer, comp_id
    assert _drive(_app(), controls={tab.SEARCH_ID: "becas"}, changed=f"{SEARCH_CLEAR}.n_clicks") == {}  # the "x" shown, not clicked


def test_actualizar_datos_reads_the_files_again(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    def load(force_refresh: bool = False) -> tuple[list[dict], dict]:
        seen.append(force_refresh)
        return [dict(record) for record in AIDS], _status()

    monkeypatch.setattr(tab, "load_aid_records", load)
    seen.clear()  # the layout above was rendered with the stub
    app = _app()  # rendering the layout reads the files once
    _drive(app, controls={tab.KIND_ID: GRANT})
    _drive(app, controls={tab.KIND_ID: GRANT}, clicks={REFRESH: 1}, changed=f"{REFRESH}.n_clicks")
    assert seen == [False, False, True]

    assert _drive(app, changed=f"{REFRESH}.n_clicks") == {}  # the button shown, not clicked
    assert seen == [False, False, True]


def test_an_empty_result_says_so_and_keeps_the_pager_quiet() -> None:
    answer = _drive(_app(), controls={tab.SEARCH_ID: "nada de nada"})

    texts = _texts(_table(answer))
    assert "Ninguna ayuda con estos filtros" in texts and "Solo convocatorias abiertas" in texts
    assert _pager(answer) == "0 ayudas" and _disabled(answer) == {PREV: True, NEXT: True}


def test_a_failure_is_shown_in_the_tab_instead_of_breaking_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args, **kwargs):
        raise RuntimeError("archivo corrupto")

    monkeypatch.setattr(tab, "_view", broken)
    answer = _drive(_app(), controls={tab.KIND_ID: GRANT})

    texts = _texts(_table(answer))
    assert "No se pudo actualizar la lista de ayudas" in texts and "archivo corrupto" in texts
    assert tab.PAGE_STORE_ID not in answer and all(comp_id not in answer for comp_id in FILTERS)


@pytest.fixture
def paged(monkeypatch: pytest.MonkeyPatch) -> dash.Dash:
    """The tab with 40 records: two pages of 25."""
    monkeypatch.setattr(tab, "load_aid_records", lambda force_refresh=False: ([dict(record) for record in AIDS + EXTRAS], _status()))
    return _app()


def test_the_pager_walks_the_pages(paged: dash.Dash) -> None:
    first = _drive(paged)
    assert _listed(_table(first)) == _names("JABHCDGEFI") + [f"Extra {index}" for index in range(15)]
    assert _pager(first) == "Mostrando 1–25 de 40 · Página 1 de 2"
    assert _disabled(first) == {PREV: True, NEXT: False}

    second = _drive(paged, page=1, clicks={NEXT: 1}, changed=f"{NEXT}.n_clicks")
    assert _listed(_table(second)) == [f"Extra {index}" for index in range(15, 30)]
    assert _pager(second) == "Mostrando 26–40 de 40 · Página 2 de 2" and second[tab.PAGE_STORE_ID] == {"data": 2}
    assert _disabled(second) == {PREV: False, NEXT: True}

    back = _drive(paged, page=2, clicks={PREV: 1}, changed=f"{PREV}.n_clicks")
    assert back[tab.PAGE_STORE_ID] == {"data": 1}
    assert _drive(paged, page=2, changed=f"{NEXT}.n_clicks") == {}  # Next shown, not clicked
    assert _drive(paged, page=1, changed=f"{PREV}.n_clicks") == {}  # Prev shown, not clicked


def test_the_page_size_is_the_one_the_user_chose(paged: dash.Dash) -> None:
    fifty = _drive(paged, per_page=50)

    assert len(_listed(_table(fifty))) == 40 and _pager(fifty) == "Mostrando 1–40 de 40 · Página 1 de 1"
    assert _pager(_drive(paged, per_page=3)) == "Mostrando 1–25 de 40 · Página 1 de 2"  # not one of the choices: the default
