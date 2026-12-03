"""The callbacks that may fire when the page loads are six, and no more (T-330).

AGENTS.md asks ``prevent_initial_call=True`` on every callback: one that fires on mount asks for a page the
layout had just drawn, one request per opening. Six fire on load on purpose — the one that draws the open tab
(``render_active_tab``) and the subtab dispatcher of the five tabs rendered lazily inside it — and each listens to
a single ``active_tab``. Any other callback that fires on load, here or in a tab added later, fails this test.
"""

from src.web.dashboard.app import app

# The id of the Tabs each of the six listens to, and what it draws.
ON_LOAD = {
    "dashboard-tabs": "the open tab",
    "courses-main-tabs": "the open subtab of Courses",
    "feeds-source-tabs-main": "the open subtab of Feeds",
    "knowledge-source-tabs-main": "the open subtab of Knowledge Garden",
    "scavenging-main-tabs": "the open subtab of Shopping + Scavenging",
    "skills-mcp-source-tabs": "the open subtab of Skills & MCPs",
}


def _firing_on_load() -> list[dict]:
    return [entry for entry in app._callback_list if not entry["prevent_initial_call"]]


def test_only_the_six_that_draw_a_tab_fire_on_load():
    firing = _firing_on_load()

    assert sorted(entry["inputs"][0]["id"] for entry in firing) == sorted(ON_LOAD), [entry["output"][:70] for entry in firing]
    for entry in firing:
        (single,) = entry["inputs"]
        outputs = entry["output"].strip(".").split("...") if entry["output"].startswith("..") else [entry["output"]]
        assert single["property"] == "active_tab", entry["output"]
        assert outputs == ["tab-content.children"] or all(output.endswith("-activate.data") for output in outputs), outputs
