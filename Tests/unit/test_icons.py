"""The icons the dashboard draws itself (T-167).

The dashboard loads no icon font, and the ``fas fa-*`` classes of its files painted nothing for months. An icon is a
span now: ``components/shared/icons.py`` names it and ``assets/css/icons.css`` draws it, as a mask in the colour of
the text.
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from dash import html

from src.utils.file_system import get_project_root
from src.web.dashboard.components.shared.icons import ICONS, icon

DASHBOARD = Path(get_project_root()) / "src" / "web" / "dashboard"
SHEET = DASHBOARD / "assets" / "css" / "icons.css"
SHEET_URL = "/assets/css/icons.css"
LEGACY_SHEET = DASHBOARD / "assets" / "style.css"
BLANKET_RULE = re.compile(r"(\*:not\(\.table\)[^{}]*)\{[^{}]*background-color:\s*#1E1E2E\s*!important;")


def _rules() -> dict[str, str]:
    """The rules of the icon sheet: selector, then its declarations, comments out."""
    text = re.sub(r"/\*.*?\*/", "", SHEET.read_text(encoding="utf-8"), flags=re.S)
    return {selector.strip(): declarations for selector, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", text)}


def _specificity(selector: str) -> tuple[int, int, int]:
    """(ids, classes, elements) of a selector, the classes inside ``:not()`` counted."""
    ids = len(re.findall(r"#[\w-]+", selector))
    classes = len(re.findall(r"\.[\w-]+", selector))
    left = re.sub(r"[.#][\w-]+|::?[\w-]+(\([^)]*\))?", "", selector)
    elements = len(re.findall(r"(?:^|[\s>+~])[a-zA-Z][\w-]*", left))
    return ids, classes, elements


def _props(component: Any) -> dict[str, Any]:
    return component.to_plotly_json()["props"]


def _walk(node: Any) -> Iterator[Any]:
    yield node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _walk(child)
    elif children is not None and not isinstance(children, (str, int, float)):
        yield from _walk(children)


def test_the_sheet_draws_every_icon_and_nothing_else():
    drawn = {selector[len(".wt-icon-") :] for selector in _rules() if selector.startswith(".wt-icon-")}
    assert drawn == ICONS
    for name in sorted(ICONS):
        rule = _rules()[f".wt-icon-{name}"].strip()
        assert rule.startswith('--wt-icon: url("data:image/svg+xml,%3Csvg%20'), name
        assert "viewBox=%220%200%2024%2024%22" in rule and "stroke-width=%222%22" in rule, name
        assert rule.endswith('%3C/svg%3E");'), name


def test_an_icon_is_an_em_box_masked_by_its_drawing():
    box = _rules()[".wt-icon"]
    for declaration in (
        "display: inline-block;",
        "width: 1em;",
        "height: 1em;",
        "flex-shrink: 0;",
        "-webkit-mask: var(--wt-icon) no-repeat center / 100% 100%;",
        "mask: var(--wt-icon) no-repeat center / 100% 100%;",
    ):
        assert declaration in box, declaration


def test_the_colour_of_the_strokes_outranks_the_blanket_rule_of_the_legacy_sheet():
    """The legacy sheet paints the background of every element the page colour, with ``!important``: only a rule that outranks it gets the mask its colour."""
    (blanket,) = BLANKET_RULE.findall(LEGACY_SHEET.read_text(encoding="utf-8"))
    assert _specificity(blanket) == (0, 4, 0)
    strokes = "#react-entry-point .wt-icon"
    assert _specificity(strokes) == (1, 1, 0) > _specificity(blanket)
    assert "background-color: currentColor !important;" in _rules()[strokes]


def test_the_caret_turns_while_the_summary_is_open():
    assert "transform: rotate(90deg);" in _rules()[".wt-caret-open"]


def test_icon_is_a_span_hidden_from_screen_readers_and_named_after_its_drawing():
    node = icon("database", "me-2 text-primary", id="the-icon", style={"fontSize": "2rem"})
    assert isinstance(node, html.Span)
    props = _props(node)
    assert props["className"] == "wt-icon wt-icon-database me-2 text-primary"
    assert props["aria-hidden"] == "true"  # a decoration: nothing to stop on
    assert props["id"] == "the-icon" and props["style"] == {"fontSize": "2rem"}
    assert _props(icon("zap"))["className"] == "wt-icon wt-icon-zap"


def test_an_icon_the_sheet_does_not_draw_is_an_error():
    with pytest.raises(ValueError, match="unknown icon 'toolbox'"):
        icon("toolbox")


def test_the_caret_of_the_system_summary_is_an_icon_that_turns():
    from src.web.dashboard import app as dashboard_app

    layout = dashboard_app.app.layout
    (caret,) = [node for node in _walk(layout() if callable(layout) else layout) if getattr(node, "id", None) == "ops-summary-caret"]
    assert isinstance(caret, html.Span) and _props(caret)["className"] == "wt-icon wt-icon-chevron-right me-1"
    assert dashboard_app.toggle_ops_summary(1) == (True, "wt-icon wt-icon-chevron-right wt-caret-open me-1")
    assert dashboard_app.toggle_ops_summary(2) == (False, "wt-icon wt-icon-chevron-right me-1")


def test_no_icon_font_class_is_left_in_the_dashboard():
    """``fas fa-*`` without a font: an empty element that took a margin and painted nothing."""
    helper = DASHBOARD / "components" / "shared" / "icons.py"
    left = [path.relative_to(DASHBOARD).as_posix() for path in DASHBOARD.rglob("*.py") if path != helper and re.search(r"\bfa[bsrl]? fa-", path.read_text(encoding="utf-8"))]
    assert left == []


def test_the_sheet_is_served_once_ahead_of_the_final_one():
    from src.web.dashboard import app as dashboard_app

    client = dashboard_app.app.server.test_client()
    assert client.get(SHEET_URL).status_code == 200
    page = client.get("/").get_data(as_text=True)
    assert 'id="react-entry-point"' in page  # the id the colour rule rests on
    assert page.count("css/icons.css") == 1
    assert page.index("css/icons.css") < page.index("zz_visual_refresh.css")
