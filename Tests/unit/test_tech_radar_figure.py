"""The Tech Radar figure, and the theme every graph of the dashboard is drawn in.

The graph was an empty rectangle in production: the legacy sheet painted every Plotly layer svg, and the two
upper layers covered the plot (guard in test_visual_refresh_guards.py). Under it sat a figure nobody had seen:
all the bubbles of a quadrant-and-ring cell on one spot, their names on top of one another, dark text on the
dark paper and a hover that indexed records as if they were lists.
"""

from datetime import datetime, timedelta
from types import SimpleNamespace

import dash_bootstrap_components as dbc
import pytest
from dash import dcc

from src.web.dashboard.components import metrics_tab, spanish_public_aid_tab
from src.web.dashboard.components import tech_radar_tab as tab
from src.web.dashboard.utils import DARK_FIGURE

RECORD = {"tech": "docker", "quadrant": "Platforms", "mentions": 9, "sources": ["Hacker News"], "examples": [], "ring": "Adopt"}
ADOPT_CROWD = [{**RECORD, "tech": f"tech{index}", "mentions": 70 - index} for index in range(10)]  # Platforms x Adopt: ten technologies, as in the real data


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def _texts(value) -> list[str]:
    """Every string a component tree shows."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [text for child in value for text in _texts(child)]
    if hasattr(value, "children"):
        return _texts(value.children)
    return []


def _spots(fig):
    return [(x, y) for trace in fig.data for x, y in zip(trace.x, trace.y, strict=True)]


def _layout(graph) -> dict:
    """The layout a builder hands to dcc.Graph, as a figure or in its dict form."""
    figure = graph.figure if hasattr(graph, "figure") else graph
    return figure["layout"] if isinstance(figure, dict) else figure.to_plotly_json()["layout"]


# --- The theme ---


def test_every_graph_is_drawn_for_the_dark_dashboard():
    """Plotly draws for a white page by default: dark text, and nothing to see once the paper is painted dark."""
    closing = (datetime.now() + timedelta(days=3)).isoformat()
    graphs = {
        "radar": tab._build_radar_figure([RECORD]),
        "radar, nothing detected": tab._build_radar_figure([]),
        "metrics, errors": metrics_tab.create_error_chart({"news_get_devto": 2}),
        "metrics, no errors": metrics_tab.create_error_chart({}),
        "metrics, time series": metrics_tab.create_time_series_chart([{"timestamp": datetime.now(), "name": "news_get_devto", "error_count": 0, "duration": 12.5}]),
        "metrics, no time series": metrics_tab.create_time_series_chart([]),
        "aids, category": spanish_public_aid_tab.create_category_chart([{"category": "innovacion"}]),
        "aids, no aids": spanish_public_aid_tab.create_category_chart([]),
        "aids, scope": spanish_public_aid_tab.create_scope_chart([{"scope": {"scope": "nacional"}}]),
        "aids, timeline": spanish_public_aid_tab.create_status_timeline([{"title": "Ayuda", "closing_date": closing, "category": "innovacion", "status": "abierta"}]),
    }

    for name, graph in graphs.items():
        layout = _layout(graph)
        assert layout["paper_bgcolor"] == DARK_FIGURE["paper_bgcolor"], name
        assert layout["plot_bgcolor"] == DARK_FIGURE["plot_bgcolor"], name
        assert "template" in layout, name


def test_the_theme_keeps_the_card_visible():
    assert DARK_FIGURE["paper_bgcolor"] == "rgba(0, 0, 0, 0)"
    assert DARK_FIGURE["plot_bgcolor"] == "rgba(0, 0, 0, 0)"


# --- One spot per bubble ---


def test_the_bubbles_of_a_cell_do_not_share_a_spot():
    fig = tab._build_radar_figure(ADOPT_CROWD)
    trace = fig.data[0]

    spots = _spots(fig)
    assert len(set(spots)) == len(ADOPT_CROWD)
    assert all(1.5 < x < 2.5 for x, _ in spots)  # inside the Platforms column whatever the figure's width
    assert list(trace.text) == [record["tech"] for record in ADOPT_CROWD]


def test_the_most_mentioned_sits_on_the_ring_line_and_the_others_where_there_is_room():
    spots = dict(zip((record["tech"] for record in ADOPT_CROWD), _spots(tab._build_radar_figure(ADOPT_CROWD)), strict=True))

    assert spots["tech0"] == pytest.approx((2.0, 2.0))  # Adopt is the second ring from the bottom
    assert spots["tech1"] == pytest.approx((1.72, 2.0)) and spots["tech2"] == pytest.approx((2.28, 2.0))
    assert all(y > 2.0 for x, y in list(spots.values())[3:])  # above the line: Adopt has no ring above it
    assert len({y for _, y in spots.values()}) == 3  # three rows, the same step between them


def test_assess_spreads_below_its_line():
    assess = [{**RECORD, "tech": f"tech{index}", "mentions": 2, "ring": "Assess"} for index in range(5)]
    ys = [y for _, y in _spots(tab._build_radar_figure(assess))]

    assert ys[:3] == [0.0, 0.0, 0.0] and all(y < 0.0 for y in ys[3:])  # a row on the line, the next one below it: the room Assess has


def test_a_column_holds_one_cell_per_ring():
    """The slots are counted per ring: Platforms has ten in Adopt and two in Trial, and the first version sent Trial's two into Adopt's rows."""
    trial = [{**RECORD, "tech": "raspberry pi", "mentions": 5, "ring": "Trial"}, {**RECORD, "tech": "azure", "mentions": 4, "ring": "Trial"}]
    fig = tab._build_radar_figure([*ADOPT_CROWD, *trial])
    spots = dict(zip(fig.data[0].text, _spots(fig), strict=True))  # one column, so one trace

    assert spots["raspberry pi"] == pytest.approx((2.0, 1.0)) and spots["azure"] == pytest.approx((1.72, 1.0))  # the first slots of their own cell
    assert spots["tech0"] == pytest.approx((2.0, 2.0))  # and the cell above keeps its first slot


def test_two_rows_leave_room_for_the_name_under_the_upper_bubble():
    """Rows are 0.6 of a ring apart: no bubble is wider than 48 px, so the name under an upper bubble clears the lower one when a ring is 100 px."""
    fig = tab._build_radar_figure(ADOPT_CROWD)
    rows = sorted({y for _, y in _spots(fig)})

    assert rows == pytest.approx([2.0, 2.6, 3.2])
    assert max(fig.data[0].marker.size) <= 48


@pytest.mark.parametrize(
    "index, expected",
    [
        (0, (0.0, 0)),
        (1, (-0.28, 0)),
        (2, (0.28, 0)),
        (3, (-0.14, 1)),
        (4, (0.14, 1)),
        (5, (-0.38, 1)),
        (6, (0.38, 1)),
        (7, (0.0, 2)),
        (8, (-0.28, 2)),
        (9, (0.28, 2)),
        (10, (-0.14, 3)),
        (13, (0.38, 3)),
        (14, (0.0, 4)),
        (16, (0.28, 4)),
        (17, (-0.14, 5)),
    ],
)
def test_a_cell_has_a_slot_for_every_bubble(index, expected):
    assert tab._cell_slot(index) == expected


def test_no_seat_shares_its_offset_with_the_row_under_it():
    """A name lands between two names of the row below: every row is offset from the previous one."""
    rows: dict[int, set[float]] = {}
    for index in range(30):
        offset, row = tab._cell_slot(index)
        rows.setdefault(row, set()).add(offset)

    for row in range(1, max(rows)):
        assert not rows[row] & rows[row - 1], row


def test_a_cell_of_fifteen_keeps_fifteen_spots():
    crowd = [{**RECORD, "tech": f"tech{index}", "mentions": 70 - index} for index in range(15)]  # the figure shows 40 records at most

    spots = _spots(tab._build_radar_figure(crowd))
    assert len(set(spots)) == 15
    assert max(y for _, y in spots) == pytest.approx(2.0 + 4 * tab._ROW_STEP)  # rows 0 to 4: three, four, three, four, one


def test_the_axes_name_the_columns_and_the_rings_and_leave_room_for_every_bubble():
    fig = tab._build_radar_figure([*ADOPT_CROWD, {**RECORD, "tech": "old", "mentions": 2, "ring": "Assess"}])
    highest, lowest = max(y for _, y in _spots(fig)), min(y for _, y in _spots(fig))

    assert list(fig.layout.xaxis.ticktext) == tab._QUADRANT_ORDER
    assert list(fig.layout.yaxis.ticktext) == ["Assess", "Trial", "Adopt"]  # Hold is in the vocabulary, no count maps to it
    assert fig.layout.yaxis.range[1] >= highest + 0.25 and fig.layout.yaxis.range[0] <= lowest - 0.25
    assert list(fig.layout.xaxis.range) == [-0.5, 3.5]


@pytest.mark.parametrize("mentions, expected", [(2, 10 + 9 * 2**0.5), (9, 10 + 27), (70, 48)])
def test_a_bubble_grows_with_the_mentions_up_to_a_cap(mentions, expected):
    trace = tab._build_radar_figure([{**RECORD, "mentions": mentions}]).data[0]

    assert trace.marker.size == pytest.approx([expected])


# --- The names are kept apart (T-202) ---

REAL_DATA = [  # the radar of 2026-11-30 with the local data: 29 technologies, in the order the mentions give them
    ("agent", "Techniques", 73), ("serverless", "Techniques", 6), ("rag", "Techniques", 2),
    ("claude", "Tools", 19), ("gemini", "Tools", 8), ("gpt", "Tools", 8), ("hugging face", "Tools", 7), ("postgres", "Tools", 7),
    ("qwen", "Tools", 4), ("deepseek", "Tools", 4), ("n8n", "Tools", 3), ("mysql", "Tools", 2),
    ("aws", "Platforms", 65), ("linux", "Platforms", 35), ("unraid", "Platforms", 24), ("github", "Platforms", 22), ("docker", "Platforms", 21), ("kubernetes", "Platforms", 12),
    ("cloudflare", "Platforms", 5), ("azure", "Platforms", 4), ("proxmox", "Platforms", 4), ("nginx", "Platforms", 3), ("home assistant", "Platforms", 3),
    ("python", "Languages & Frameworks", 14), ("rust", "Languages & Frameworks", 6),
    ("react", "Languages & Frameworks", 3), ("spring", "Languages & Frameworks", 3), ("javascript", "Languages & Frameworks", 3), ("typescript", "Languages & Frameworks", 3),
]


def _records(data) -> list[dict]:
    """Records as ``_extract_tech_mentions`` hands them to the figure: the ring follows the mentions."""
    return [{**RECORD, "tech": tech, "quadrant": quadrant, "mentions": mentions, "ring": "Adopt" if mentions >= 6 else "Trial" if mentions >= 3 else "Assess"} for tech, quadrant, mentions in data]


def _names(fig) -> list[tuple[float, float, float, str, str]]:
    """One line per bubble: (x, y, radius in px, name, side its name hangs to)."""
    return [(x, y, size / 2, text, position.split(" ")[0]) for trace in fig.data for x, y, size, text, position in zip(trace.x, trace.y, trace.marker.size, trace.text, trace.textposition, strict=True)]


def _meetings(fig) -> list[str]:
    """What the figure draws too close: names nearer than the clearance to another name, or to a bubble that is not theirs."""
    low, high = fig.layout.yaxis.range
    unit_px = tab._PLOT_HEIGHT / (high - low)
    bubbles = [(x, y, radius, name) for x, y, radius, name, _ in _names(fig)]
    sides = [side for *_, side in _names(fig)]
    found = []
    for index, (bubble, side) in enumerate(zip(bubbles, sides, strict=True)):
        box = tab._name_box(bubble, side, unit_px)
        found += [f"{bubble[3]} meets {other[3]}" for other, other_side in zip(bubbles[index + 1 :], sides[index + 1 :], strict=True) if tab._overlap(box, tab._name_box(other, other_side, unit_px))]
        found += [f"{bubble[3]} crosses {other[3]}" for rank, other in enumerate(bubbles) if rank != index and tab._overlap_circle(box, other, unit_px)]
    return found




@pytest.mark.parametrize(
    "offsets, expected",
    [
        ([0.0], ["bottom"]),
        ([0.0, -0.28], ["top", "bottom"]),  # the first two seats of a row of three, in the order the slots hand them out
        ([0.0, -0.28, 0.28], ["top", "bottom", "bottom"]),
        ([-0.14, 0.14, -0.38, 0.38], ["top", "bottom", "bottom", "top"]),
        ([-0.14, 0.14, -0.38], ["top", "bottom", "bottom"]),
    ],
)
def test_the_side_of_a_name_follows_its_place_in_the_row_from_left_to_right(offsets, expected):
    assert tab._label_sides(offsets) == expected


def test_a_row_keeps_the_alternate_sides_when_nothing_meets():
    """Neighbours in a row are a quarter of a column apart and their names 20 to 90 px wide: every name under its bubble, they ran into one another (T-202).

    Under and over from left to right is where every name starts, and where it stays while nothing meets. One bubble alone keeps its name under it, where it was.
    """
    three = [("tech0", "Platforms", 70), ("tech1", "Platforms", 60), ("tech2", "Platforms", 50)]
    fig = tab._build_radar_figure(_records([*three, ("alone", "Tools", 2)]))

    assert {name: side for *_, name, side in _names(fig)} == {"tech0": "top", "tech1": "bottom", "tech2": "bottom", "alone": "bottom"}


@pytest.mark.parametrize(
    "data",
    [
        pytest.param([(f"tech{index}", "Platforms", 70 - index) for index in range(10)], id="ten short names in a cell"),
        pytest.param(REAL_DATA, id="the radar of 2026-11-30, 29 technologies"),
    ],
)
def test_no_name_meets_another_nor_touches_a_bubble(data):
    """Every name keeps the clearance from the other names and touches no bubble but its own, on a plot 200 px wide by the column (T-202)."""
    assert _meetings(tab._build_radar_figure(_records(data))) == []


def test_a_crowd_the_plot_cannot_hold_meets_less_than_the_rows_alone(monkeypatch):
    """Fifteen in a cell make five rows, and the axis shrinks until two rows are 57 px apart: no side keeps every name off every bubble there. The
    names still never meet one another, and fewer of them end on a bubble than with the rows alone."""
    fifteen = _records([(f"tech{index}", "Platforms", 70 - index) for index in range(15)])
    final = _meetings(tab._build_radar_figure(fifteen))
    monkeypatch.setattr(tab, "_name_sides", lambda bubbles, preferred, unit_px: list(preferred))
    rows_alone = _meetings(tab._build_radar_figure(fifteen))

    assert not [meeting for meeting in final if " meets " in meeting]
    assert len(final) < len(rows_alone) and any(" meets " in meeting for meeting in rows_alone)


def test_the_names_the_rows_start_with_met_and_the_final_ones_do_not(monkeypatch):
    """A row between two rings is 0.4 of a ring under the ring above: its names over its bubbles land in the band of the names under the ring above,
    and «unraid» sat right on «home assistant». With the rows alone the names meet; with the sides chosen, they do not."""
    monkeypatch.setattr(tab, "_name_sides", lambda bubbles, preferred, unit_px: list(preferred))
    rows_alone = _meetings(tab._build_radar_figure(_records(REAL_DATA)))
    monkeypatch.undo()

    assert "unraid meets home assistant" in rows_alone and "aws meets docker" in rows_alone
    final = tab._build_radar_figure(_records(REAL_DATA))
    assert _meetings(final) == []
    assert {name: side for *_, name, side in _names(final)}["unraid"] == "top"


def test_a_name_counts_wide_so_the_room_it_gets_covers_the_font():
    """The plot asks for Open Sans, a tenth wider than Arial where it is installed: every name of the real radar, as the browser drew it that day."""
    drawn = {"aws": 21.6, "linux": 27.0, "unraid": 35.0, "docker": 38.2, "kubernetes": 62.0, "hugging face": 71.5, "home assistant": 84.5}

    for name, width in drawn.items():
        assert width <= tab._name_width(name) < width * 1.2, name


def _room_above(fig) -> float:
    """Pixels between the highest bubble and the top of the plot."""
    low, high = fig.layout.yaxis.range
    return (high - max(y for _, y in _spots(fig))) * tab._PLOT_HEIGHT / (high - low)


def test_the_top_of_the_axes_keeps_room_for_a_name_above_the_highest_bubble():
    """A name above the outermost row was never there before: the 0.3 units of air above it cut such a name by up to 8 px."""
    five = [{**RECORD, "tech": f"tech{index}", "mentions": 70 - index} for index in range(5)]  # a row of three, then two: the right one of the two is named above
    fig = tab._build_radar_figure(five)

    assert fig.data[0].textposition[4] == "top center" and fig.data[0].marker.size[4] == pytest.approx(48)  # the widest bubble, in the highest row, named above
    assert _room_above(fig) == pytest.approx(24 + tab._NAME_ROOM, abs=1)


def test_the_edge_keeps_the_air_it_had_when_no_name_hangs_towards_it():
    assert tab._edge_pad(0.0, 3.8) == tab._edge_pad(11.4 + tab._NAME_ROOM, 3.8) == 0.3  # the 0.3 units already hold the name of a small bubble
    assert tab._edge_pad(24 + tab._NAME_ROOM, 3.8) > 0.3  # a 48 px bubble needs more
    assert tab._build_radar_figure([RECORD]).layout.yaxis.range == pytest.approx([-0.3, 2.3])  # its name is under it: the axis is the one it always was


# --- The hover ---


def test_the_hover_reads_the_record():
    record = {**RECORD, "sources": ["Hacker News", "InfoQ"]}
    trace = tab._build_radar_figure([record]).data[0]

    assert [list(row) for row in trace.customdata] == [[9, 2, "Hacker News, InfoQ", "Adopt", "Platforms"]]
    assert all(f"%{{customdata[{index}]}}" in trace.hovertemplate for index in range(5))
    assert "%{x}" not in trace.hovertemplate and "%{y}" not in trace.hovertemplate  # both are numbers now


# --- The Metrics charts are named by their card (T-203) ---

RUN = {"timestamp": datetime.now(), "name": "news_get_devto", "error_count": 0, "duration": 12.5}


def test_the_metric_figures_carry_no_title():
    """A title inside the figure came out in Plotly's own font and colour (T-203): the card header names the chart."""
    built = {
        "errors": metrics_tab.create_error_chart({"news_get_devto": 2}),
        "no errors": metrics_tab.create_error_chart({}),
        "time series": metrics_tab.create_time_series_chart([RUN]),
        "no time series": metrics_tab.create_time_series_chart([]),
    }

    for name, figure in built.items():
        assert not figure.layout.title.text, name
    assert built["errors"].layout.xaxis.title.text == "ETL Source" and built["errors"].layout.yaxis.title.text == "Error Count"  # the axes stay in the figure
    assert built["time series"].layout.xaxis.title.text == "Date" and built["time series"].layout.yaxis.title.text == "Runs / Errors"


def test_each_metric_chart_is_named_and_described_by_its_card_header(monkeypatch):
    summary = {"total_sources": 1, "avg_success_rate": 100.0, "total_items_processed": 10, "total_errors": 0, "last_24h_errors": 1, "last_updated": None}
    manager = SimpleNamespace(
        load_data=lambda force_refresh=False: None, get_metrics_summary=lambda: summary, get_time_series_data=lambda days=7: [RUN], get_error_counts=lambda: {"news_get_devto": 1}, metrics_data=[]
    )
    monkeypatch.setattr(metrics_tab, "metrics_manager", manager)
    monkeypatch.setattr(metrics_tab, "_load_freshness_summary", lambda: None)
    layout = metrics_tab.render_metrics_tab()

    for graph_id, title, description in (
        ("metrics-time-series-chart", "ETL Performance Trends (Last 7 Days)", None),
        ("metrics-error-chart", "Error Distribution", "Error count by source, last 24 hours"),
    ):
        (graph,) = [node for node in _walk(layout) if isinstance(node, dcc.Graph) and node.id == graph_id]
        (card,) = [node for node in _walk(layout) if isinstance(node, dbc.Card) and any(child is graph for child in _walk(node))]
        shown = _texts(card.children[0])  # the header, above the body that holds the graph
        assert title in shown, graph_id
        assert (description in shown) if description else True, graph_id
        assert not graph.figure.layout.title.text, graph_id  # and the figure repeats none of it
