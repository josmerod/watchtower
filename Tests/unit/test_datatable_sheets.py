"""The two DataTables of the dashboard paint their own cells (T-287).

The 4chan table has carried its activity colours since spec FA4, and they never showed: two rules of the sheets forced a
background and a colour on every ``.dash-cell`` with ``!important``, which beats the inline style of a conditional rule.
These guards keep the sheets from covering a cell again, and the two tables on the palette of part 3b.
"""

import re
from pathlib import Path

from src.web.dashboard.components import fourchan_tab, metrics_tab

ASSETS = Path(__file__).resolve().parents[2] / "src" / "web" / "dashboard" / "assets"
SHEETS = ("style.css", "zz_visual_refresh.css", "css/mobile_responsive.css")
BEFORE_THE_PALETTE = ("#2D2B55", "#CDD6F4", "#3C3970", "#A37FFF", "#252343", "#1E1E2E")
OF_THE_LIGHT_THEME = ("#f8d7da", "#d1e7dd", "#f8f9fa", "rgb(230, 230, 230)", "#721c24", "#0f5132")


def _rules(sheet: str) -> list[tuple[str, str]]:
    """(selector, declarations) of every rule of a sheet, comments removed; a rule inside a media query keeps its prefix."""
    text = re.sub(r"/\*.*?\*/", "", (ASSETS / sheet).read_text(encoding="utf-8"), flags=re.S)
    return [tuple(part.strip() for part in chunk.rsplit("{", 1)) for chunk in text.split("}") if "{" in chunk]


def _reaches_a_cell(selector: str) -> bool:
    """Whether one of the comma-separated selectors of a rule reaches the cells of a DataTable.

    The active cell alone (``.cell--selected``, the state class dash-table puts on it) is not "the cells": the one rule that
    paints it with ``!important`` gives it its row's colour once the details of Metrics are closed (T-286), and beats nothing
    a conditional rule of a table may say while they are open.
    """
    for part in selector.split(","):
        if ".cell--selected" in part:
            continue
        without_exceptions = re.sub(r":not\([^)]*\)", "", part)
        if ".dash-cell" in without_exceptions or (".dash-spreadsheet-container td" in part and ":not(.dash-cell)" not in part):
            return True
    return False


def test_no_sheet_forces_a_colour_on_a_cell():
    offenders = []
    for sheet in SHEETS:
        assert _rules(sheet), f"{sheet} could not be read"
        for selector, declarations in _rules(sheet):
            if not _reaches_a_cell(selector) or ":hover" in selector:  # the hover of a cell may paint it
                continue
            forced = [line.strip() for line in declarations.split(";") if re.search(r"(background|(?<![-\w])color)\s*:", line) and "!important" in line]
            if forced:
                offenders.append((sheet, selector, forced))

    assert offenders == [], f"a cell can no longer be painted by its table: {offenders}"


def test_the_sheets_covered_a_cell_before_and_do_not_now():
    """The guard above has teeth: the rule that hid the colours is the one it refuses."""
    covering = ".dash-cell, .dash-spreadsheet-container td"

    assert _reaches_a_cell(covering) and _reaches_a_cell(".dash-table-container .dash-cell")
    assert not _reaches_a_cell(".dash-spreadsheet-container td:not(.dash-cell)")
    assert re.search(r"(background|(?<![-\w])color)\s*:", "background-color: #2D2B55 !important; color: #CDD6F4 !important; border-right: 1px solid #3C3970 !important;")
    assert not re.search(r"(background|(?<![-\w])color)\s*:", "border-color: var(--wt-border) !important; padding: 10px 12px !important;")


def _metric(name: str, rate: float, *, status: str = "success", errors: int = 0) -> dict:
    return {"name": name, "last_run_time": None, "items_processed": 10, "runs_7d": 3, "success_rate": rate, "avg_duration": 1.0, "error_count": errors, "status": status}


def _table(metrics: list[dict]):
    (table,) = [node for node in _components(metrics_tab.create_metrics_table(metrics)) if getattr(node, "id", None) == "metrics-table"]
    return table


def test_the_metrics_table_paints_only_a_low_rate():
    """The light-theme rows it painted by status would have shown on the dark palette the moment no sheet covered them."""
    table = _table([_metric("alpha", 100.0), _metric("beta", 90.0, status="failed", errors=2)])

    assert [row["low_rate"] for row in table.data] == [0, 1]
    assert [column["id"] for column in table.columns if not column.get("hidden")] == ["name", "last_run_time", "runs_7d", "items_processed", "success_rate", "avg_duration", "error_count", "status"]
    assert [column["id"] for column in table.columns if column.get("hidden")] == ["low_rate"]
    (active, stripes, low_rate) = table.style_data_conditional
    assert active == {"if": {"state": "active"}, "backgroundColor": "color-mix(in srgb, var(--wt-accent) 18%, transparent)"}  # T-286: the accent on the asked cell
    assert stripes == {"if": {"row_index": "odd"}, "backgroundColor": "#1b263a"}
    assert low_rate["if"] == {"filter_query": "{low_rate} > 0", "column_id": "success_rate"}
    assert low_rate["color"] == "var(--wt-bad)" and "var(--wt-bad)" in low_rate["backgroundColor"]
    assert table.style_cell["backgroundColor"] == "transparent" and table.style_cell["color"] == "var(--wt-text)"
    assert table.style_data["backgroundColor"] == "transparent"
    assert table.style_header["backgroundColor"] == "var(--wt-surface-raised)"
    shown = str((table.style_cell, table.style_header, table.style_data, table.style_data_conditional)).upper()
    assert not any(colour.upper() in shown for colour in BEFORE_THE_PALETTE + OF_THE_LIGHT_THEME)


def test_the_4chan_table_speaks_in_variables():
    """Every colour of the board table is a variable of the palette or one of its two stripe and selection values."""
    threads = [
        {"board": "vg", "thread_id": 1, "subject": "/vg/ one", "comment": "op", "last_modified": 1_700_000_000, "replies": 300, "images": 1, "url": "https://boards.4chan.org/vg/thread/1"},
        {"board": "vg", "thread_id": 2, "subject": "/vg/ two", "comment": "op", "last_modified": 1_700_000_000, "replies": 30, "images": 1, "url": "https://boards.4chan.org/vg/thread/2"},
    ]
    (table,) = [node for node in _components(fourchan_tab.create_board_table("vg", threads)) if getattr(node, "id", None) == "4chan-table-vg"]

    styles = [table.style_cell, table.style_header, table.style_data, *table.style_data_conditional, *table.css]
    colours = [value for style in styles for value in (style.values() if isinstance(style, dict) else []) if isinstance(value, str)]
    assert all("var(--wt-" in colour or colour in ("#1b263a",) for colour in colours if ("#" in colour or "color" in colour)), colours
    assert (fourchan_tab.HOT_COLOR, fourchan_tab.WARM_COLOR) == ("var(--wt-good)", "var(--wt-warn)")


def _components(node) -> list:
    from dash.development.base_component import Component

    if isinstance(node, Component):
        return [node] + _components(getattr(node, "children", None))
    if isinstance(node, (list, tuple)):
        return [found for child in node for found in _components(child)]
    return []
