"""The 4chan Generals tab (T-248): every word in Spanish, the activity column still a number, the search results.

The threads are a fixture written under tmp_path; the tab's ``DATA_FILE`` and its repository are pointed there, so
nothing under the real ``data/`` is read. The clock is fixed, so relative times and activity scores are exact. The
search callback is called the way the browser calls it: POST /_dash-update-component on a Dash app through Flask's
test client.

Since T-458 the tab reads an epoch with its zone and takes ``now()`` on the clock of UTC. The clock of the fixture is
one instant, and ``TestTheClock`` reads a thread under the clock of Madrid and under that of UTC (``Tests/etl/clocks``)
and under the zone of the production container across its change of hour.
"""

import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import dash
import dash_bootstrap_components as dbc
import pytest
from dash import html
from dash.dash_table.DataTable import DataTable

from src.web.dashboard.components import fourchan_tab as tab
from Tests.etl.clocks import madrid_clock, utc_clock

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)  # the instant the tab's clock reads: the first of December of 2026, noon in UTC
LONG_OP = ">be me\nop text goes here\n" + "x" * 200  # longer than the preview keeps


class _Clock(datetime):
    """datetime with a fixed now(): ``NOW``, aware on the clock asked for and naive on the wall clock of UTC without one."""

    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)


def _ts(**ago: float) -> int:
    """A unix timestamp ``ago`` before NOW (``hours=2``, ``minutes=45``, ``days=2``)."""
    return int((NOW - timedelta(**ago)).timestamp())


def _thread(board: str, subject: str | None, replies: int, last_modified: int, comment: str | None = "op text") -> dict[str, Any]:
    """A thread as the ETL writes it."""
    return {"board": board, "thread_id": 101, "subject": subject, "comment": comment, "last_modified": last_modified, "replies": replies, "images": 3, "url": f"https://boards.4chan.org/{board}/thread/101"}


def _threads() -> list[dict[str, Any]]:
    """Three threads: 120 replies in 2 h (60,00 an hour), 12 in 2 h (6,00), 4 in 2 h (2,00, without a subject)."""
    return [
        _thread("g", "/ldg/ - Local Diffusion General", 12, _ts(hours=2), LONG_OP),
        _thread("g", "/dpt/ - Daily Programming Thread", 120, _ts(hours=2)),
        _thread("diy", None, 4, _ts(hours=2)),
    ]


@pytest.fixture
def clock(monkeypatch) -> None:
    monkeypatch.setattr(tab, "datetime", _Clock)


@pytest.fixture
def data_file(tmp_path, monkeypatch) -> Path:
    """The tab's data file under tmp_path, and a repository built on it (a fresh cache per test)."""
    path = tmp_path / "4chan_generals" / "output" / "latest.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(tab, "DATA_FILE", path)
    monkeypatch.setattr(tab, "fourchan_repo", tab.FourChanRepository())
    return path


def _write(path: Path, threads: list[dict[str, Any]]) -> None:
    path.write_text(json.dumps(threads), encoding="utf-8")


def _walk(node: Any) -> Any:
    """Yield every component in a Dash component tree, depth first."""
    yield node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _walk(child)
    elif children is not None and not isinstance(children, str):
        yield from _walk(children)


def _texts(node: Any) -> list[str]:
    """Every string a component tree shows, in the order the page has them."""
    if isinstance(node, str):
        return [node]
    children = getattr(node, "children", None)
    if isinstance(children, str):
        return [children]
    if isinstance(children, (list, tuple)):
        return [text for child in children for text in _texts(child)]
    return [] if children is None else _texts(children)


def _placeholders(node: Any) -> list[str]:
    return [component.placeholder for component in _walk(node) if isinstance(getattr(component, "placeholder", None), str) and component.placeholder]


def _component(node: Any, class_name: str, **match: Any) -> Any:
    """The first component of a class in a tree (and its id, when asked)."""
    for component in _walk(node):
        if type(component).__name__ == class_name and all(getattr(component, key, None) == value for key, value in match.items()):
            return component
    raise AssertionError(f"no {class_name} {match} in the tree")


def _components(node: Any, class_name: str) -> list[Any]:
    return [component for component in _walk(node) if type(component).__name__ == class_name]


def _table(layout: Any, board: str) -> Any:
    return _component(layout, "DataTable", id=f"4chan-table-{board}")


def _json_texts(node: Any) -> Any:
    """Yield every text a component tree serialised by the endpoint shows or holds as placeholder."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, (int, float)):
        yield str(node)  # a cell that is a number shows as its text
    elif isinstance(node, dict):
        props = node.get("props", {})
        for key in ("children", "placeholder", "header"):
            yield from _json_texts(props.get(key))
    elif isinstance(node, list):
        for child in node:
            yield from _json_texts(child)


# The strings the tab wrote in English before T-248: none may survive as a whole word in what the interface says.
ENGLISH_LEFT = (
    "Active",
    "Threads",
    "Displaying",
    "Boards are sorted",
    "View Thread",
    "Thread URL",
    "Last Modified",
    "OP (preview)",
    "Activity",
    "Subject",
    "Replies",
    "No 4chan Data",
    "Data Available",
    "Expected data location",
    "detected",
    "Error loading",
    "Please run",
    "No active",
    "filter data",
    "Toggle filter",
    "(sin subject)",
)


def _assert_no_english(texts: list[str]) -> None:
    joined = "\n".join(texts)
    for word in ENGLISH_LEFT:
        assert re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![a-z])", joined) is None, f"English left: {word!r} in {texts}"


def _search_app() -> dash.Dash:
    app = dash.Dash("test-4chan", suppress_callback_exceptions=True)
    app.layout = html.Div(id="root")
    tab.register_fourchan_callbacks(app)
    return app


def _search(app: dash.Dash, term: str | None) -> Any:
    body = {
        "output": "4chan-global-results.children",
        "outputs": {"id": "4chan-global-results", "property": "children"},
        "inputs": [{"id": "4chan-global-search", "property": "value", "value": term}],
        "changedPropIds": ["4chan-global-search.value"],
        "state": [],
    }
    response = app.server.test_client().post("/_dash-update-component", json=body)
    assert response.status_code == 200, response.get_data(as_text=True)[-500:]
    return response.get_json()["response"]["4chan-global-results"]["children"]


class TestHeader:
    def test_title_and_summary(self, data_file, clock):
        _write(data_file, _threads())
        layout = tab.render_fourchan_tab()
        (title,) = _components(layout, "H2")

        assert "".join(_texts(title)) == "📑 4chan – Hilos General activos"
        assert type(title.children[1]).__name__ == "Em" and title.children[1].children == "General"  # «General» in italics, no literal asterisks
        (summary,) = _components(layout, "P")[:1]  # the one under the title
        assert "".join(_texts(summary)) == "Mostrando 3 hilos General activos en 2 boards. Los boards van ordenados por nivel de actividad (los más activos primero)."

    def test_one_thread_one_board_in_the_singular(self, data_file, clock):
        _write(data_file, _threads()[1:2])

        assert "Mostrando 1 hilo General activo en 1 board. " in _texts(tab.render_fourchan_tab())

    def test_search_box(self, data_file, clock):
        """The box is the input itself (dbc.Input): dcc.Input puts the class on a wrapper and the 211 px input inside
        it cut the placeholder after «boa» in the browser."""
        _write(data_file, _threads())
        (box,) = _components(tab.render_fourchan_tab(), "Input")

        assert isinstance(box, dbc.Input) and box.id == "4chan-global-search" and box.debounce is True
        assert box.placeholder == "🔎 Buscar en todos los boards… (ej. /dpt/, rust, homelab)" and "form-control" in box.className

    def test_the_preview_wraps_so_the_link_stays_on_the_page(self, data_file, clock):
        """The table's own stylesheet keeps every cell on one line: a one-line preview is a floor of 799 px, and with these
        headers (143 px wider than the English ones) the table measured 1369 px on a 1366 px page, the link column past the
        edge. Wrapping, it measures 1228 px in a 1231 px container. The floor keeps a phone's rows at four lines."""
        _write(data_file, _threads())
        table = _table(tab.render_fourchan_tab(), "g")

        assert getattr(table, "style_cell_conditional", None) == [{"if": {"column_id": "preview"}, "whiteSpace": "normal", "minWidth": "240px"}]
        styles = [table.style_cell, table.style_header, table.style_data, *table.style_data_conditional]
        assert [rule for rule in styles if rule.get("whiteSpace") == "nowrap"] == []

    def test_board_tabs_and_headings(self, data_file, clock):
        _write(data_file, _threads())
        layout = tab.render_fourchan_tab()
        tabs = _components(layout, "Tab")

        assert [tab_.label for tab_ in tabs] == ["/g/ (2)", "/diy/ (1)"]  # the board with more threads first
        assert ["".join(_texts(h5)) for h5 in _components(layout, "H5")] == ["/g/ – 2 hilos General", "/diy/ – 1 hilo General"]
        assert [text for text in _texts(layout) if "Tecnología" in text or "Bricolaje" in text] == ["Tecnología: hardware, software y programación", "Bricolaje: mejoras del hogar y proyectos maker"]

    def test_nothing_english_in_the_interface(self, data_file, clock):
        _write(data_file, _threads())
        layout = tab.render_fourchan_tab()

        _assert_no_english(_texts(layout))
        for board in ("g", "diy"):
            table = _table(layout, board)
            _assert_no_english([column["name"] for column in table.columns] + [table.filter_options["placeholder_text"]])
            _assert_no_english([rule["if"]["filter_query"] for rule in table.style_data_conditional if "filter_query" in rule["if"]])


class TestBoardTable:
    def test_columns_have_spanish_names_and_stable_ids(self, data_file, clock):
        _write(data_file, _threads())
        table = _table(tab.render_fourchan_tab(), "g")

        assert [column["name"] for column in table.columns] == ["Actividad (respuestas/h)", "Última modificación", "Vista previa del hilo", "Enlace al hilo"]
        assert [column["id"] for column in table.columns] == ["activity", "modified", "preview", "link"]
        assert table.columns[3]["presentation"] == "markdown"  # the link renders as «Ver hilo»
        assert table.filter_options == {"placeholder_text": "Filtrar…"}  # the table's own placeholder is English
        assert table.sort_by == [{"column_id": "activity", "direction": "desc"}]

    def test_the_activity_stays_a_number_with_a_comma_decimal(self, data_file, clock):
        """A score made text would sort as text («10,0» before «9,0»): it stays a number and the table formats it."""
        _write(data_file, _threads())
        table = _table(tab.render_fourchan_tab(), "g")

        assert [row["activity"] for row in table.data] == [60.0, 6.0]  # the most active first
        assert table.columns[0]["type"] == "numeric"
        assert table.columns[0]["format"]["locale"] == {"decimal": ","} and table.columns[0]["format"]["specifier"] == ".2f"
        # The bands are the board's own (T-287): of two threads, the hotter one is the hot band and the other the warm one
        assert [dict(rule["if"]) for rule in table.style_data_conditional if "filter_query" in rule["if"]] == [
            {"filter_query": "{activity} >= 60.00", "column_id": "activity"},
            {"filter_query": "{activity} >= 6.00 && {activity} < 60.00", "column_id": "activity"},
        ]
        layout = tab.render_fourchan_tab()
        (legend,) = ["".join(_texts(p)) for p in _components(layout, "P") if "el cuarto más activo" in "".join(_texts(p))][:1]
        assert legend == "● el cuarto más activo del board (≥ 60,00 respuestas/h) · ● el cuarto siguiente (≥ 6,00) · sin color, el resto"

    def test_the_colours_are_the_palette_s_and_inline(self, data_file, clock):
        """The cells are painted by the table itself with the palette's variables: no sheet forces a colour on them (T-287)."""
        _write(data_file, _threads())
        table = _table(tab.render_fourchan_tab(), "g")

        hot = next(rule for rule in table.style_data_conditional if rule.get("fontWeight") == "600")
        assert hot["color"] == "var(--wt-good)" and "var(--wt-good)" in hot["backgroundColor"]
        assert table.style_cell["backgroundColor"] == "transparent" and table.style_cell["color"] == "var(--wt-text)"
        assert table.style_data["backgroundColor"] == "transparent"
        assert next(rule for rule in table.style_data_conditional if rule["if"] == {"row_index": "odd"})["backgroundColor"] == "#1b263a"
        old = ("#2D2B55", "#CDD6F4", "#3C3970", "#A37FFF", "#252343")
        shown = str((table.style_cell, table.style_header, table.style_data, table.css)).upper()
        assert not any(colour in shown for colour in old), "a colour of the palette before part 3b is still in the table"

    def test_cells(self, data_file, clock):
        _write(data_file, _threads())
        first, second = _table(tab.render_fourchan_tab(), "g").data

        assert first["link"] == "[Ver hilo](https://boards.4chan.org/g/thread/101)"
        assert first["modified"] == "2 h" and second["modified"] == "2 h"
        assert first["preview"] == "op text"
        assert second["preview"] == LONG_OP[: tab.PREVIEW_CHARS] + "…"
        assert set(first) == {"activity", "modified", "preview", "link"}

    def test_without_an_op_or_a_time_the_cell_says_so(self, data_file, clock):
        _write(data_file, [_thread("g", "/hsg/ - Home Server General", 4, None, None)])

        (row,) = _table(tab.render_fourchan_tab(), "g").data

        assert row["preview"] == "—" and row["modified"] == "—"
        assert row["activity"] == 0.0 and row["link"] == "[Ver hilo](https://boards.4chan.org/g/thread/101)"  # no time: no activity, as before

    def test_the_tooltip_of_the_preview_is_the_whole_op(self, data_file, clock):
        """The preview cuts the OP at 120 characters: the hover gives it all, as the column always meant to."""
        _write(data_file, _threads())
        first, second = _table(tab.render_fourchan_tab(), "g").tooltip_data

        assert second["preview"] == {"value": LONG_OP, "type": "markdown"}
        assert first["preview"] == {"value": "op text", "type": "markdown"}
        assert second["link"] == {"value": "https://boards.4chan.org/g/thread/101"} and second["modified"] == {"value": "2 h"} and second["activity"] == {"value": "6,00"}

    def test_relative_times(self, clock):
        assert tab._relative_date(_ts(minutes=45)) == "45 min"
        assert tab._relative_date(_ts(seconds=30)) == "1 min"  # never «0 min»
        assert tab._relative_date(_ts(hours=3)) == "3 h"
        assert tab._relative_date(_ts(days=2)) == "2 d"
        assert tab._relative_date(time.time() + 3600) == "ahora"  # a clock ahead of ours
        assert tab._relative_date(None) == "—" and tab._relative_date("") == "—"
        assert tab._relative_date("not a time") == "not a time"

    def test_board_descriptions(self, monkeypatch):
        assert tab.get_board_description("g") == "Tecnología: hardware, software y programación"
        assert set(tab.DEFAULT_BOARDS) <= set(tab.BOARD_DESCRIPTIONS_ES)  # every board the ETL lists today has its text

        monkeypatch.setitem(tab.DEFAULT_BOARDS, "zz", "Zeta - things and stuff")  # a board added to the ETL later
        assert tab.get_board_description("zz") == "things and stuff"  # what the ETL says, after its dash
        monkeypatch.setitem(tab.DEFAULT_BOARDS, "yy", "Why no dash")
        assert tab.get_board_description("yy") == "Why no dash"
        assert tab.get_board_description("xx") == "Board /xx/"


# The zone of the production container, with its change of hour: what the doubles of ``Tests/etl/clocks`` keep out of theirs.
ZONE_OF_THE_CONTAINER = ZoneInfo("Europe/Madrid")


def _clock_of_the_container(moment: datetime) -> type[datetime]:
    """``datetime`` for the tab in a process whose zone is that of the production container (``TZ=Europe/Madrid``) and whose clock reads ``moment``.

    The double of ``madrid_clock`` with the real zone in place of its fixed hour of winter. A clock or an epoch read
    without a zone comes back on the wall clock of that zone, as CPython reads it there; a read that names its zone is
    the real one.
    """

    class ContainerClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else moment.astimezone(ZONE_OF_THE_CONTAINER).replace(tzinfo=None)

        @classmethod
        def fromtimestamp(cls, timestamp, tz=None):
            if tz is None:
                return datetime.fromtimestamp(timestamp, ZONE_OF_THE_CONTAINER).replace(tzinfo=None)
            return datetime.fromtimestamp(timestamp, tz)

    return ContainerClock


class TestTheClock:
    """T-458: the epoch of a thread is read with its zone, and ``now()`` is taken on the clock of UTC."""

    @pytest.mark.parametrize("clock", [madrid_clock, utc_clock], ids=["Madrid's clock", "UTC's clock"])
    def test_a_thread_is_as_old_as_it_is_whatever_the_zone_of_the_machine(self, monkeypatch, clock) -> None:
        """The doubles of ``Tests/etl/clocks``: a read without a zone goes wrong the way it does in a process of that zone.

        Three hours old, past the floor of one hour of the score: 12 replies in 3 hours are 4 an hour.
        """
        monkeypatch.setattr(tab, "datetime", clock(NOW))
        thread = {"replies": 12, "last_modified": _ts(hours=3)}

        assert tab._relative_date(thread["last_modified"]) == "3 h"
        assert tab._activity_score(thread) == 4.0

    def test_a_thread_of_before_a_change_of_hour_is_as_old_as_it_is(self, monkeypatch) -> None:
        """On the 25th of October of 2026 the clocks of the zone of the container went back, at three to two in the morning.

        A thread last modified at 22:30 UTC the day before and read at 01:15 UTC is 2 hours and 45 minutes old, and 55
        replies in that time are 20 an hour. On two clocks of the machine read without their zone, it was 1 hour and 45
        minutes old («1 h») and scored 31,43: the hour that was repeated is counted twice.
        """
        read_at = datetime(2026, 10, 25, 1, 15, tzinfo=UTC)
        monkeypatch.setattr(tab, "datetime", _clock_of_the_container(read_at))
        thread = {"replies": 55, "last_modified": int(datetime(2026, 10, 24, 22, 30, tzinfo=UTC).timestamp())}

        assert tab._relative_date(thread["last_modified"]) == "2 h"
        assert tab._activity_score(thread) == 20.0


class TestActivityBands:
    """T-287: the two bands are relative to the board, over absolute floors."""

    def test_a_fast_board_bands_its_own_fourths(self):
        scores = [round(1 + index * 0.5, 2) for index in range(100)]  # 1 … 50,5 replies an hour

        hot, warm = tab._activity_bands(scores)

        assert (hot, warm) == (38.0, 25.5)  # the 75th and the 50th of the board: the fixed 20 / 5 painted everything hot

    def test_a_slow_board_keeps_the_floors(self):
        assert tab._activity_bands([0.2, 0.4, 0.6, 0.8]) == (5.0, 1.0)  # nothing here is hot or warm
        assert tab._activity_bands([0.2, 0.4, 0.6, 12.0]) == (5.0, 1.0)  # one busy thread: the floor, not its fourth, decides

    def test_nothing_and_ties(self):
        assert tab._activity_bands([]) == (5.0, 1.0)
        assert tab._activity_bands([7.0] * 30) == (7.0, 7.0)  # a board where every thread moves alike: all hot, none warm

    def test_the_two_threads_of_the_fixture(self):
        assert tab._activity_bands([60.0, 6.0]) == (60.0, 6.0)


class TestEmptyStates:
    def test_without_a_file(self, data_file, clock):
        texts = _texts(tab.render_fourchan_tab())

        assert texts == [
            "Sin datos de 4chan todavía.",
            "No se han encontrado hilos General de 4chan. Ejecuta FourChanGeneralsETL para generar la última instantánea.",
            f"Ubicación esperada de los datos: {data_file}",
        ]
        _assert_no_english(texts)

    def test_an_empty_file(self, data_file, clock):
        _write(data_file, [])

        assert _texts(tab.render_fourchan_tab())[0] == "Sin datos de 4chan todavía."

    def test_a_board_without_threads(self, clock):
        (alert,) = _components(tab.create_board_table("zz", []), "Alert")

        assert _texts(alert) == ["No se ha detectado ningún hilo General activo en /zz/ (Board /zz/)."]

    def test_a_broken_board_says_so_in_spanish(self, clock):
        alert = tab.create_board_table("g", ["not a thread"])

        assert type(alert).__name__ == "Alert" and _texts(alert)[0].startswith("Error al crear la tabla del board /g/: ")

    def test_a_broken_tab_says_so_in_spanish(self, data_file, monkeypatch):
        _write(data_file, [{"subject": "a record without a board"}])  # KeyError inside the render

        (alert,) = _components(tab.render_fourchan_tab(), "Alert")
        assert _texts(alert)[0].startswith("Error al cargar la pestaña de 4chan: ")


class TestSearch:
    def test_results_in_spanish(self, data_file, clock):
        """The OP text is searched too: the three threads match, the most active first."""
        _write(data_file, _threads())
        texts = list(_json_texts(_search(_search_app(), "op text")))

        assert "🔎 3 hilos en 2 boards para «op text»" in texts
        assert [text for text in texts if text in ("Board", "Título", "Actividad (respuestas/h)", "Respuestas", "Última modificación")] == [
            "Board",
            "Título",
            "Actividad (respuestas/h)",
            "Respuestas",
            "Última modificación",
        ]
        assert "60,00" in texts and "6,00" in texts and "2,00" in texts and texts.count("2 h") == 3  # comma decimal; the relative time of each
        assert texts.index("60,00") < texts.index("6,00") < texts.index("2,00")
        assert texts.count("/g/") == 2 and texts.count("/diy/") == 1 and "120" in texts and "12" in texts and "4" in texts
        assert "(sin título)" in texts  # the thread without a subject
        _assert_no_english(texts)

    def test_one_match_in_the_singular(self, data_file, clock):
        _write(data_file, _threads())
        texts = list(_json_texts(_search(_search_app(), "general")))

        assert "🔎 1 hilo en 1 board para «general»" in texts and "/ldg/ - Local Diffusion General" in texts

    def test_no_match(self, data_file, clock):
        _write(data_file, _threads())

        assert list(_json_texts(_search(_search_app(), "zzz"))) == ["Sin resultados para «zzz» en ningún board."]

    def test_a_blank_term_clears_the_results(self, data_file, clock):
        _write(data_file, _threads())

        cleared = _search(_search_app(), "   ")

        assert cleared["type"] == "Div" and not cleared["props"]["children"]

    def test_a_failure_says_so_in_spanish(self, data_file, monkeypatch):
        _write(data_file, _threads())

        def boom():
            raise RuntimeError("boom")

        monkeypatch.setattr(tab, "load_4chan_data", boom)
        assert list(_json_texts(_search(_search_app(), "general"))) == ["Error en la búsqueda: RuntimeError: boom"]  # the type before the message (T-410)

    def test_the_search_does_not_fire_on_mount(self):
        app = _search_app()

        (callback,) = [entry for entry in app._callback_list if entry["output"] == "4chan-global-results.children"]
        assert callback["prevent_initial_call"] is True
