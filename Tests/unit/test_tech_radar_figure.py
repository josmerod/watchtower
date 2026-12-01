"""The Tech Radar figure, and the theme every graph of the dashboard is drawn in.

The graph was an empty rectangle in production: the legacy sheet painted every Plotly layer svg, and the two
upper layers covered the plot (guard in test_visual_refresh_guards.py). Under it sat a figure nobody had seen:
all the bubbles of a quadrant-and-ring cell on one spot, their names on top of one another, dark text on the
dark paper and a hover that indexed records as if they were lists.
"""

from datetime import datetime
from itertools import combinations
from types import SimpleNamespace

import dash_bootstrap_components as dbc
import pytest
from dash import dcc

from src.web.dashboard.components import metrics_tab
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
    return [(x, y) for trace in fig.data if trace.mode == "markers" for x, y in zip(trace.x, trace.y, strict=True)]


def _layout(graph) -> dict:
    """The layout a builder hands to dcc.Graph, as a figure or in its dict form."""
    figure = graph.figure if hasattr(graph, "figure") else graph
    return figure["layout"] if isinstance(figure, dict) else figure.to_plotly_json()["layout"]


# --- The theme ---


def test_every_graph_is_drawn_for_the_dark_dashboard():
    """Plotly draws for a white page by default: dark text, and nothing to see once the paper is painted dark."""
    # The Ayudas tab draws no graph since T-142: one table serves every portal.
    graphs = {
        "radar": tab._build_radar_figure([RECORD]),
        "radar, nothing detected": tab._build_radar_figure([]),
        "metrics, errors": metrics_tab.create_error_chart({"news_get_devto": 2}),
        "metrics, no errors": metrics_tab.create_error_chart({}),
        "metrics, time series": metrics_tab.create_time_series_chart([{"timestamp": datetime.now(), "name": "news_get_devto", "error_count": 0, "duration": 12.5}]),
        "metrics, no time series": metrics_tab.create_time_series_chart([]),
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


def _bubbles(fig) -> list[tuple[float, float, float, str]]:
    """(x, y, radius in px, name) of every bubble where it sits, from the traces that draw the bubbles."""
    return [(x, y, size / 2, text) for trace in fig.data if trace.mode == "markers" for x, y, size, text in zip(trace.x, trace.y, trace.marker.size, trace.text, strict=True)]


def _names(fig) -> list[tuple[float, float, float, str, str]]:
    """One line per bubble: (x, y, radius in px, name, side its name hangs to), from the trace that draws the name.

    ``x`` is where the name is anchored: the seat of its bubble plus its slide.
    """
    return [(x, y, size / 2, text, position.split(" ")[0]) for trace in fig.data if "text" in trace.mode for x, y, size, text, position in zip(trace.x, trace.y, trace.marker.size, trace.text, trace.textposition, strict=True)]


def _slides(fig) -> dict[str, float]:
    """How far every name slides along its row, in px at the narrowest column."""
    return {name: (name_x - seat_x) * tab._COLUMN_PX for (seat_x, _y, _radius, name), (name_x, *_rest) in zip(_bubbles(fig), _names(fig), strict=True)}


def _meetings(fig) -> list[str]:
    """What the figure draws too close: names nearer than the clearance to another name, or to a bubble that is not theirs."""
    low, high = fig.layout.yaxis.range
    unit_px = tab._PLOT_HEIGHT / (high - low)
    bubbles, sides = _bubbles(fig), [side for *_, side in _names(fig)]
    shifts = list(_slides(fig).values())
    found = []
    for index, (bubble, side) in enumerate(zip(bubbles, sides, strict=True)):
        box = tab._name_box(bubble, side, unit_px, shifts[index])
        found += [f"{bubble[3]} meets {other[3]}" for other, other_side, shift in zip(bubbles[index + 1 :], sides[index + 1 :], shifts[index + 1 :], strict=True) if tab._overlap(box, tab._name_box(other, other_side, unit_px, shift))]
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
    """Every name keeps the clearance from the other names and touches no bubble but its own, on a plot 186 px wide by the column (T-202)."""
    assert _meetings(tab._build_radar_figure(_records(data))) == []


def _rows_alone(monkeypatch) -> None:
    """Leave every name where its row puts it: no side is changed and nothing slides."""
    monkeypatch.setattr(tab, "_place_names", lambda bubbles, preferred, unit_px: (list(preferred), [0.0] * len(bubbles)))


def test_a_crowd_the_plot_cannot_hold_meets_less_than_the_rows_alone(monkeypatch):
    """Fifteen in a cell make five rows, and the axis shrinks until two rows are 57 px apart: no side keeps every name off every bubble there. The
    names still never meet one another, and fewer of them end on a bubble than with the rows alone."""
    fifteen = _records([(f"tech{index}", "Platforms", 70 - index) for index in range(15)])
    final = _meetings(tab._build_radar_figure(fifteen))
    _rows_alone(monkeypatch)
    rows_alone = _meetings(tab._build_radar_figure(fifteen))

    assert not [meeting for meeting in final if " meets " in meeting]
    assert len(final) < len(rows_alone) and any(" meets " in meeting for meeting in rows_alone)


def test_the_names_the_rows_start_with_met_and_the_final_ones_do_not(monkeypatch):
    """A row between two rings is 0.4 of a ring under the ring above: its names over its bubbles land in the band of the names under the ring above,
    and «unraid» sat right on «home assistant». With the rows alone the names meet; with the sides chosen, they do not."""
    _rows_alone(monkeypatch)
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

    assert _names(fig)[4][2:] == (24, "tech4", "top")  # the widest bubble, 48 px, in the highest row, named above
    assert _room_above(fig) == pytest.approx(24 + tab._NAME_ROOM, abs=1)


def test_the_edge_keeps_the_air_it_had_when_no_name_hangs_towards_it():
    assert tab._edge_pad(0.0, 3.8) == tab._edge_pad(11.4 + tab._NAME_ROOM, 3.8) == 0.3  # the 0.3 units already hold the name of a small bubble
    assert tab._edge_pad(24 + tab._NAME_ROOM, 3.8) > 0.3  # a 48 px bubble needs more
    assert tab._build_radar_figure([RECORD]).layout.yaxis.range == pytest.approx([-0.3, 2.3])  # its name is under it: the axis is the one it always was


# --- The names of 2026-12-01 at the widths of the strict walk (T-268) ---

# The public dashboard's radar of 2026-12-01: 35 technologies, each cell in the order the figure seats it. «raspberry pi» and
# «cloudflare» (five mentions each, Trial in Plataformas) are neighbours on their row and both names hang under their bubbles:
# over «cloudflare» lands under «home assistant», and over «raspberry pi» the same, so no change of side parts them.
RADAR_1201 = [
    ("agent", "Techniques", 122), ("ci/cd", "Techniques", 4), ("serverless", "Techniques", 3), ("quantization", "Techniques", 2),
    ("claude", "Tools", 21), ("gemini", "Tools", 14), ("postgres", "Tools", 8),
    ("qwen", "Tools", 5), ("gpt", "Tools", 5), ("sqlite", "Tools", 4), ("docker compose", "Tools", 3), ("n8n", "Tools", 3),
    ("deepseek", "Tools", 2), ("ollama", "Tools", 2), ("grafana", "Tools", 2), ("hugging face", "Tools", 2),
    ("aws", "Platforms", 75), ("linux", "Platforms", 45), ("docker", "Platforms", 32), ("github", "Platforms", 31), ("unraid", "Platforms", 23),
    ("kubernetes", "Platforms", 16), ("proxmox", "Platforms", 13), ("azure", "Platforms", 8), ("nginx", "Platforms", 7),
    ("cloudflare", "Platforms", 5), ("raspberry pi", "Platforms", 5), ("gitlab", "Platforms", 3), ("home assistant", "Platforms", 3),
    ("python", "Languages & Frameworks", 11), ("rust", "Languages & Frameworks", 7), ("typescript", "Languages & Frameworks", 7),
    ("java", "Languages & Frameworks", 3), ("next.js", "Languages & Frameworks", 2), ("react", "Languages & Frameworks", 2),
]

# How the browser draws the figure, measured on the public dashboard in Chromium at 100 % zoom that day: the width of a column
# of the plot at each width of the walk (the figure is 926 px wide at 1000 px; the y-axis title, the right margin and the
# colour bar take the rest), the height of the plot (560 px minus the margins and the 13 px of the x-axis title), and Plotly's
# way with a name: its near edge 1.25 radii from the centre of its bubble, 1.75 px further above than below, a line 13 px high.
WALK_COLUMNS = {1000: 186.0, 1100: 209.75, 1280: 252.0, 1366: 272.25}
DRAWN_HEIGHT, DRAWN_LINE, DRAWN_GAP, WALK_AIR = 477, 13, 1.75, 6
# The width of every name as the browser drew it (Open Sans, 11 px).
DRAWN_1201 = {
    "agent": 32.0, "ci/cd": 26.5, "serverless": 55.9, "quantization": 68.1,
    "claude": 36.2, "gemini": 37.1, "postgres": 47.7, "qwen": 29.4, "gpt": 18.7, "sqlite": 30.0,
    "docker compose": 90.1, "n8n": 21.0, "deepseek": 52.6, "ollama": 36.6, "grafana": 42.0, "hugging face": 71.5,
    "aws": 21.6, "linux": 27.0, "docker": 38.2, "github": 35.1, "unraid": 35.0, "kubernetes": 62.0, "proxmox": 48.9,
    "azure": 31.0, "nginx": 30.8, "cloudflare": 54.4, "raspberry pi": 66.8, "gitlab": 30.8, "home assistant": 84.5,
    "python": 38.3, "rust": 22.4, "typescript": 55.2, "java": 24.2, "next.js": 38.1, "react": 28.6,
}


def _drawn(fig, column: float) -> list[tuple[str, tuple[float, float, float, float], tuple[float, float, float]]]:
    """Where the browser draws every name on a screen whose column is ``column`` px wide: the name, its box, and its bubble as (centre x, centre y, radius), from the top left of the plot."""
    low, high = fig.layout.yaxis.range
    unit = DRAWN_HEIGHT / (high - low)
    drawn = []
    for (seat, _y, _radius, _name), (x, y, radius, name, side) in zip(_bubbles(fig), _names(fig), strict=True):
        half, centre_x, centre_y = DRAWN_1201[name] / 2, (x + 0.5) * column, (high - y) * unit
        reach = 1.25 * radius
        box = (centre_x - half, centre_y - reach - DRAWN_LINE - DRAWN_GAP, centre_x + half, centre_y - reach - DRAWN_GAP) if side == "top" else (centre_x - half, centre_y + reach - DRAWN_GAP, centre_x + half, centre_y + reach - DRAWN_GAP + DRAWN_LINE)
        drawn.append((name, box, ((seat + 0.5) * column, centre_y, radius)))  # the bubble stays on its seat: only the name slides
    return drawn


def _strict_walk(drawn) -> list[str]:
    """What the strict walk reports («Tech Radar: no two names within 6 px», radar_shot.py): every pair whose horizontal and vertical gaps are both under 6 px."""
    near = []
    for (name_a, a, _), (name_b, b, _) in combinations(drawn, 2):
        dx, dy = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
        if dx > -WALK_AIR and dy > -WALK_AIR:
            near.append(f"{name_a} / {name_b}: {min(-dx, -dy):.1f} px")
    return near


@pytest.mark.parametrize("width, column", WALK_COLUMNS.items())
def test_no_two_names_come_within_6_px_at_the_widths_of_the_walk(width, column):
    """The strict walk's check, on the radar of 2026-12-01 (T-268): it failed at 1100 and 1000 px, «raspberry pi» on «cloudflare»."""
    assert _strict_walk(_drawn(tab._build_radar_figure(_records(RADAR_1201)), column)) == []


def test_the_plot_keeps_the_width_its_names_are_placed_for(monkeypatch):
    """Below the narrowest width of the walk the columns shrink under names that keep their size: 22 pairs lay on one another at 390 px, in every
    engine (T-266). The plot keeps the width of a 1000 px screen, four 186 px columns, and scrolls sideways inside its card."""
    monkeypatch.setattr(tab, "_extract_tech_mentions", lambda *args, **kwargs: [RECORD])
    card = tab._render_radar_plot()
    plot = next(node for node in _walk(card) if getattr(node, "id", None) == "tech-radar-plot")
    body = next(node for node in _walk(card) if isinstance(node, dbc.CardBody))
    assert plot.style["minWidth"] == f"{tab._FIGURE_MIN_WIDTH}px" and body.style == {"overflowX": "auto"}
    assert tab._FIGURE_MIN_WIDTH - 79 - 103 == tab._COLUMN_PX * len(tab._QUADRANT_ORDER)  # the plot gets its four columns: 926 − 182 = 744


def test_the_way_out_that_slides_least_is_the_one_taken():
    """The sides come first and know nothing of the slide: on 2026-12-01 they kept «cloudflare» over its bubble, where it misses «home assistant»'s name
    by a hair, and the slide then cost 56 px, 44 of them «home assistant»'s, a name three times its bubble wide. Under its bubble the row clears with
    20 px between «cloudflare» and «raspberry pi»: so «cloudflare» ends where its row puts it, «home assistant» does not move, and the two
    neighbours share those 20 px."""
    fig = tab._build_radar_figure(_records(RADAR_1201))
    slides = _slides(fig)

    assert {name: side for *_, name, side in _names(fig)}["cloudflare"] == "bottom"
    assert slides["home assistant"] == 0
    assert abs(slides["cloudflare"]) + abs(slides["raspberry pi"]) == pytest.approx(20) and slides["cloudflare"] * slides["raspberry pi"] <= 0
    assert sum(abs(slide) for slide in slides.values()) < 40


# --- A name slides along its row (T-268) ---

UNIT = 100.0  # px per ring in these placements
RASPBERRY, CLOUDFLARE = (1.72, 1.0, 11.06, "raspberry pi"), (2.0, 1.0, 11.06, "cloudflare")  # neighbours on a row of Trial: 52 px apart at the narrowest column


def _cap(bubble) -> float:
    """How far a name may slide: half of the narrower of itself and its bubble."""
    return max(tab._name_width(bubble[3]) / 2, bubble[2])


def test_nothing_slides_while_no_name_meets_another():
    apart = [(column, 2.0, 24.0, name) for column, name in enumerate(["aws", "linux", "docker", "python"])]

    assert tab._name_slides(apart, ["bottom"] * 4, UNIT) == [0.0] * 4


def test_a_name_that_only_grazes_a_bubble_does_not_slide():
    """Crossing a bubble is the sides' business. A slide is for a name that meets a name, and where it lands must clear every bubble."""
    upper, under = (1.0, 2.0, 24.0, "linux"), (1.0, 1.4, 24.0, "docker")  # the lower disc reaches into the band of «linux»'s name; four px of slide would clear it

    assert tab._overlap_circle(tab._name_box(upper, "bottom", UNIT), under, UNIT) > 0
    assert tab._name_slides([upper, under], ["bottom", "bottom"], UNIT) == [0.0, 0.0]


def test_a_name_slides_to_the_nearest_spot_where_it_meets_no_name():
    slides = tab._name_slides([RASPBERRY, CLOUDFLARE], ["bottom", "bottom"], UNIT)
    needed = tab._name_width("raspberry pi") / 2 + tab._name_width("cloudflare") / 2 - 0.28 * tab._COLUMN_PX + tab._NAME_CLEARANCE  # what parts them: 20 px

    assert slides[1] == 0 and slides[0] < 0  # «raspberry pi» gives way, to the left: further from «cloudflare»
    assert -slides[0] >= needed > -slides[0] - tab._SLIDE_STEP  # the first spot that clears, none further
    assert tab._overlap(tab._name_box(RASPBERRY, "bottom", UNIT, slides[0]), tab._name_box(CLOUDFLARE, "bottom", UNIT, slides[1])) == 0


def test_the_name_whose_way_out_lies_over_a_bubble_stays():
    """A disc reaches under the spot «raspberry pi» would slide to, so sliding there costs more than it takes away: «cloudflare» gives way instead."""
    disc = (1.5, 0.6, 24.0, "docker")

    assert tab._overlap_circle(tab._name_box(RASPBERRY, "bottom", UNIT, -20.0), disc, UNIT) > tab._overlap_circle(tab._name_box(RASPBERRY, "bottom", UNIT), disc, UNIT)
    assert tab._name_slides([RASPBERRY, CLOUDFLARE, disc], ["bottom"] * 3, UNIT) == [0.0, 20.0, 0.0]


def test_the_name_with_room_slides_not_the_one_hanging_at_the_edge_of_the_plot():
    """The same two on the first column: «raspberry pi» hangs 5 px short of the left edge of the plot, with no room to slide that way, so «cloudflare» slides right."""
    first, second = (-0.28, 1.0, 11.06, "raspberry pi"), (0.0, 1.0, 11.06, "cloudflare")

    assert tab._name_slides([first, second], ["bottom", "bottom"], UNIT) == [0.0, 20.0]


def test_a_slid_name_never_leaves_more_than_half_of_itself_off_its_bubble():
    """Two names of 91 px on the 26 px seats of a row of four: parting them takes 76 px, and neither may slide past 45. So the first goes to the last
    spot within its cap, 44, and the other 28 clear what is left. Neither hangs off its bubble by more than half of itself."""
    pair = [(1.86, 1.0, 12.79, "home assistant"), (2.0, 1.0, 12.79, "home assistant")]
    slides = tab._name_slides(pair, ["bottom", "bottom"], UNIT)

    assert slides[0] < 0 and slides[1] > 0  # away from each other
    assert max(map(abs, slides)) == tab._SLIDE_STEP * int(_cap(pair[0]) // tab._SLIDE_STEP) == 44 < 76
    assert tab._overlap(tab._name_box(pair[0], "bottom", UNIT, slides[0]), tab._name_box(pair[1], "bottom", UNIT, slides[1])) == 0


def test_a_name_that_no_longer_needs_its_slide_comes_back():
    """The slides of the rows before, under sides that changed: nothing meets now, so nothing slides."""
    assert tab._name_slides([RASPBERRY, CLOUDFLARE], ["bottom", "top"], UNIT, [-22.0, 0.0]) == [0.0, 0.0]


def test_the_slide_is_a_share_of_the_column():
    """The point a name hangs from moves by its slide as a share of the column, as the seats are laid out: the column grows with the screen, and the slide with it."""
    fig = tab._build_radar_figure(_records(RADAR_1201))
    slides = _slides(fig)

    assert slides["cloudflare"] != 0
    for (seat_x, _y, _radius, _name), (name_x, *_rest) in zip(_bubbles(fig), _names(fig), strict=True):
        assert name_x == pytest.approx(seat_x + slides[_name] / tab._COLUMN_PX)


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
    assert built["errors"].layout.xaxis.title.text == "Fuente ETL" and built["errors"].layout.yaxis.title.text == "Errores"  # the axes stay in the figure
    assert built["time series"].layout.xaxis.title.text == "Fecha" and built["time series"].layout.yaxis.title.text == "Ejecuciones / errores"


def test_each_metric_chart_is_named_and_described_by_its_card_header(monkeypatch):
    summary = {"total_sources": 1, "avg_success_rate": 100.0, "total_items_processed": 10, "total_errors": 0, "last_24h_errors": 1, "last_updated": None}
    manager = SimpleNamespace(
        load_data=lambda force_refresh=False: None, get_metrics_summary=lambda: summary, get_time_series_data=lambda days=7: [RUN], get_error_counts=lambda: {"news_get_devto": 1}, metrics_data=[]
    )
    monkeypatch.setattr(metrics_tab, "metrics_manager", manager)
    monkeypatch.setattr(metrics_tab, "_load_freshness_summary", lambda: None)
    layout = metrics_tab.render_metrics_tab()

    for graph_id, title, description in (
        ("metrics-time-series-chart", "Rendimiento de los ETL (últimos 7 días)", None),
        ("metrics-error-chart", "Distribución de errores", "Errores por fuente en las últimas 24 h"),
    ):
        (graph,) = [node for node in _walk(layout) if isinstance(node, dcc.Graph) and node.id == graph_id]
        (card,) = [node for node in _walk(layout) if isinstance(node, dbc.Card) and any(child is graph for child in _walk(node))]
        shown = _texts(card.children[0])  # the header, above the body that holds the graph
        assert title in shown, graph_id
        assert (description in shown) if description else True, graph_id
        assert not graph.figure.layout.title.text, graph_id  # and the figure repeats none of it
