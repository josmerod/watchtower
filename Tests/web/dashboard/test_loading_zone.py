"""The loading state of a zone of the dashboard (T-521).

A tab switch used to leave the content of the tab before on screen, still, until the new one was drawn: up to 2 s on Tech
Radar, and a subtab said «Cargando…» in a line of its own. ``loading_zone()`` (``components/shared/loading.py``) wraps the
element a callback draws into in a ``dcc.Loading`` that shows the spinner of the final sheet over what the element holds
meanwhile. These tests pin what the wrapper declares, what the sheets draw and what each layout wraps; where the spinner
sits and when it shows was measured in a browser, and the final sheet's comment says so.
"""

from pathlib import Path

import pandas as pd
import pytest
from dash import dcc, html

from src.web.dashboard.app import _serve_layout
from src.web.dashboard.components import courses_tab, feeds_tab, games_tab, knowledge_garden_tab, scavenging_tab, skills_mcp_tab
from src.web.dashboard.components.shared.loading import DELAY_MS, loading_zone
from Tests.web.dashboard.sheet_rules import is_flagged, rules_matching, rules_of, value_of

DASHBOARD = Path(__file__).resolve().parents[3] / "src" / "web" / "dashboard"
COMPONENTS = DASHBOARD / "components"
FINAL_SHEET = DASHBOARD / "assets" / "zz_visual_refresh.css"


def _walk(node):
    """Yield every node of a Dash component tree, strings included."""
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    for child in children if isinstance(children, (list, tuple)) else [children]:
        yield from _walk(child)


def _zones(root) -> list[dcc.Loading]:
    """Every loading zone of a tree, a list of components included."""
    tops = root if isinstance(root, (list, tuple)) else [root]
    return [node for top in tops for node in _walk(top) if isinstance(node, dcc.Loading)]


def _zone_of(root, container_id: str) -> dcc.Loading:
    """The one loading zone of ``root`` whose container is ``container_id``."""
    (zone,) = [zone for zone in _zones(root) if zone.target_components == {container_id: "children"}]
    return zone


# ---------------------------------------------------------------------------
# What loading_zone() declares
# ---------------------------------------------------------------------------


def test_a_zone_keeps_its_container_and_wakes_only_when_its_children_are_written():
    container = html.Div(["what the zone holds"], id="zone", className="mt-3", style={"color": "red"})

    zone = loading_zone(container)

    assert isinstance(zone, dcc.Loading) and zone.children is container  # the id, the style and the children stay where they were
    assert zone.parent_className == "wt-loading"
    assert zone.target_components == {"zone": "children"}  # the star of a row inside does not wake it
    assert zone.overlay_style == {"visibility": "visible"}  # Dash hides the children under its spinner: here they stay
    assert zone.show_initially is False  # a zone mounted with nothing to wait for shows nothing
    assert zone.delay_show == DELAY_MS and 0 < DELAY_MS < 200  # under the delay there is no spinner to see: only a flicker
    spinner = zone.custom_spinner
    assert isinstance(spinner, html.Div) and spinner.className == "wt-spinner"  # drawn by the final sheet
    assert spinner.role == "status" and spinner.to_plotly_json()["props"]["aria-label"] == "Cargando"  # a screen reader gets a name for the wait


def test_a_pinned_zone_says_so_by_its_class():
    assert loading_zone(html.Div(id="zone"), pinned=True).parent_className == "wt-loading wt-loading-pinned"
    assert loading_zone(html.Div(id="zone")).parent_className == "wt-loading"


def test_a_container_without_an_id_is_refused():
    """Without an id no callback could be matched to the zone: the spinner would never show, and nothing would say why."""
    with pytest.raises(ValueError, match="loading_zone needs the id"):
        loading_zone(html.Div("what the zone holds"))
    with pytest.raises(ValueError, match="loading_zone needs the id"):
        loading_zone(html.Div(id=""), pinned=True)


# ---------------------------------------------------------------------------
# What the layouts wrap
# ---------------------------------------------------------------------------


def test_the_content_of_the_tab_is_a_zone_and_the_only_one_of_the_page_layout():
    layout = _serve_layout()

    (zone,) = _zones(layout)
    assert zone.target_components == {"tab-content": "children"} and zone.parent_className == "wt-loading"
    assert zone.children.id == "tab-content" and zone.children.className == "mt-3"  # where the scripts of the tabs observe the content


def _feeds():
    key = feeds_tab.FEEDS_TAB_DEFINITIONS[0]["keys"]
    return feeds_tab._shell(feeds_tab.FEEDS_TAB_DEFINITIONS[0]), f"{feeds_tab._search_id(key)}-results"


def _scavenging():
    source = scavenging_tab.SCAVENGING_SOURCES[0]
    return scavenging_tab._shell(source), f"{scavenging_tab._search_id(source['key'])}-results"


def _skills():
    source = skills_mcp_tab.SKILLS_MCP_SOURCES[0]
    return skills_mcp_tab._shell(source), f"{skills_mcp_tab._search_id(source['source'])}-results"


def _garden():
    return knowledge_garden_tab.create_knowledge_source_tab_content("lesswrong"), f"{knowledge_garden_tab._knowledge_search_id({'keys': 'lesswrong'})}-results"


def _coursera():
    return courses_tab._coursera_shell(pd.DataFrame()), "coursera-table-container"


def _udemy():
    return courses_tab._udemy_shell(pd.DataFrame()), "udemy-table-container"


def _microsoft():
    return courses_tab._ms_credentials_shell("certs", pd.DataFrame()), courses_tab.MS_CREDENTIAL_KINDS["certs"]["table_id"]


def _cloud():
    return courses_tab._cloud_sub_tab("aws-skills", "Buscar por título…", "aws-skills-language-dropdown", pd.DataFrame()), "aws-skills-table-container"


def _linkedin():
    return courses_tab.render_linkedin_learning_sub_tab(pd.DataFrame()), f"{courses_tab.LINKEDIN_PREFIX}-table-container"


def _unified():
    return courses_tab.render_all_courses_sub_tab(), "courses-global-results"


def _tracker():
    return games_tab.render_tracker_sub_tab("eshop_jp"), f"{games_tab._tracker_id('eshop_jp')}-content"


@pytest.mark.parametrize(
    "build",
    [_feeds, _scavenging, _skills, _garden, _coursera, _udemy, _microsoft, _cloud, _linkedin, _unified, _tracker],
    ids=["feeds", "scavenging", "skills", "garden", "coursera", "udemy", "microsoft", "cloud", "linkedin", "unified", "tracker"],
)
def test_the_results_container_of_every_subtab_is_a_pinned_zone(build):
    """The results of a subtab begin near the bottom edge of a short window: their spinner is the one pinned to the window."""
    shell, container_id = build()

    zone = _zone_of(shell, container_id)

    assert zone.parent_className == "wt-loading wt-loading-pinned"
    assert zone.children.id == container_id
    assert [node for node in _walk(zone.children) if isinstance(node, str)] == []  # no «Cargando…» written by hand: a hidden span at most
    assert zone.show_initially is False and zone.overlay_style == {"visibility": "visible"}


def test_the_results_container_keeps_its_scroll_style_under_the_zone():
    shell, container_id = _linkedin()

    assert _zone_of(shell, container_id).children.style == courses_tab.TABLE_SCROLL_STYLE


def test_only_loading_zone_builds_a_loading():
    """A ``dcc.Loading`` written by hand would bring Dash's own spinner, or forget the delay and flash at mount."""
    builders = [path for path in DASHBOARD.rglob("*.py") if "dcc.Loading(" in path.read_text(encoding="utf-8")]

    assert builders == [COMPONENTS / "shared" / "loading.py"]


def test_no_component_says_cargando_by_hand():
    """The ten lines of interface that said it went with T-521: the spinner says it now. The name the spinner gives a screen
    reader («Cargando», without the ellipsis) is not a line of the interface."""
    said = [path.name for path in COMPONENTS.rglob("*.py") if "Cargando…" in path.read_text(encoding="utf-8")]

    assert said == []


# ---------------------------------------------------------------------------
# What the sheets draw
# ---------------------------------------------------------------------------


def _rule(selector: str) -> dict[str, str]:
    (declarations,) = [declarations for found, declarations in rules_matching(FINAL_SHEET, selector) if found == selector]
    return declarations


def test_the_final_sheet_draws_the_spinner_of_a_tab_and_needs_no_flag():
    spinner = _rule(".wt-spinner")

    assert value_of(spinner["position"]) == "sticky" and value_of(spinner["top"]) == "30vh"  # the top of the zone, and 30 % of the window once scrolled past it
    assert value_of(spinner["animation"]).startswith("wt-spin") and "@keyframes wt-spin" in FINAL_SHEET.read_text(encoding="utf-8")
    assert value_of(_rule(".wt-loading")["min-height"]) == "6rem"  # a zone that holds nothing yet keeps a place for the spinner
    for declarations in (spinner, _rule(".wt-loading"), _rule(".wt-loading > div:has(> .wt-spinner)"), _rule(".wt-loading-pinned .wt-spinner")):
        assert not any(is_flagged(value) for value in declarations.values()), declarations


def test_the_cover_takes_no_click_and_the_spinner_of_a_subtab_is_pinned_to_the_window():
    assert value_of(_rule(".wt-loading > div:has(> .wt-spinner)")["pointer-events"]) == "none"  # what lies under the spinner stays usable

    pinned = _rule(".wt-loading-pinned .wt-spinner")
    assert value_of(pinned["position"]) == "fixed" and value_of(pinned["bottom"]) == "5rem" and value_of(pinned["top"]) == "auto"


def test_no_sheet_paints_a_zone_by_its_loading_attribute():
    """Three rules of style.css used to paint a zone while Dash marked it loading, and nothing produced that mark. The zone
    keeps what it holds and its colour, under the spinner."""
    for sheet in sorted((DASHBOARD / "assets").rglob("*.css")):
        selectors = [selector for selectors, _ in rules_of(sheet) for selector in selectors]
        assert not [selector for selector in selectors if "is-loading" in selector or "dash-loading" in selector], sheet.name
