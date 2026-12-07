"""Guard for where dropdown menus are drawn (bug found in production on 2026-11-27).

Dash draws a `dcc.Dropdown` menu as a `position: fixed` box placed in viewport coordinates. An
ancestor with `content-visibility: auto` becomes the containing block of such a box, so the menu
lands at the trigger plus the ancestor's own offset: off-screen on every tab while the stylesheet
gave that property to the tab containers. No unit test could see it. This one reads the stylesheet
and refuses any rule that leaves a dropdown under `content-visibility: auto`.
"""

import re
from pathlib import Path

# The checkout, where the sheet is: the project root of a test session is a folder of its own (T-461).
STYLESHEET = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard" / "assets" / "zz_visual_refresh.css"
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")


def split_selectors(selector_list: str) -> list[str]:
    """The selectors of a list, split on the commas outside its brackets: `:has()` takes a list of its own."""
    selectors, depth, start = [], 0, 0
    for position, character in enumerate(selector_list):
        depth += character == "("
        depth -= character == ")"
        if character == "," and depth == 0:
            selectors.append(selector_list[start:position])
            start = position + 1
    selectors.append(selector_list[start:])
    return [selector.strip() for selector in selectors if selector.strip()]


def selectors_that_skip_rendering(css: str) -> list[str]:
    """Every selector of a rule that sets `content-visibility: auto`."""
    selectors = []
    for selector_list, body in RULE.findall(re.sub(r"/\*.*?\*/", "", css, flags=re.S)):
        if not re.search(r"content-visibility:\s*auto", body):
            continue
        # The first rule inside a media block carries the block's preamble in front of its selector.
        selector_list = re.sub(r"@media[^{]*\{", "", selector_list)
        selectors.extend(split_selectors(selector_list))
    return selectors


def test_a_container_that_holds_a_dropdown_is_never_skipped():
    guarded = selectors_that_skip_rendering(STYLESHEET.read_text(encoding="utf-8"))

    assert guarded, "the rendering guard is gone: off-screen cards and tables are not laid out on purpose"
    uncovered = [selector for selector in guarded if ":not(:has(.dash-dropdown))" not in selector]
    assert not uncovered, f"a dropdown inside {uncovered} would open its menu away from its trigger"


def test_only_a_card_that_holds_something_tall_is_skipped():
    """Until a skipped card is drawn the browser stands 720 px in its place, and WebKit draws it a frame after the scroll that
    brings it in: under the old guard a card a few lines tall was a blank block six times its size (T-266 in Valencia and
    «Precios», T-315 everywhere else). Only a card that holds a table, a plot or a map goes under it now, and once drawn a
    card keeps the size it had."""
    css = STYLESHEET.read_text(encoding="utf-8")
    guarded = selectors_that_skip_rendering(css)
    cards = [selector for selector in guarded if selector.startswith(".card")]
    assert cards and all(re.search(r"\.card:not\(:has\(\.dash-dropdown\)\):has\(\.table, \.dash-table-container, \.js-plotly-plot, \.leaflet-container\)$", selector) for selector in cards), cards
    assert "contain-intrinsic-size: auto 1px auto 720px;" in css


def test_the_guard_is_read_from_the_rules_not_from_the_comments():
    css = "/* talks about content-visibility: auto */ .tab-pane { color: red; } @media (max-width: 768px) {\n  .card,\n  .table-responsive {\n    content-visibility: auto;\n  }\n}"

    assert selectors_that_skip_rendering(css) == [".card", ".table-responsive"]
    assert selectors_that_skip_rendering(".card { content-visibility: visible; }") == []
    assert selectors_that_skip_rendering(".card:not(:has(.a)):has(.b, .c), .d:not(:has(.a)) { content-visibility: auto; }") == [".card:not(:has(.a)):has(.b, .c)", ".d:not(:has(.a))"]
