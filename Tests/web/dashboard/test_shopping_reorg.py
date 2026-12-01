"""Shopping + Scavenging (T-148, T-132): the Deals tab and the token-based Product Hunt ETL are gone.

The tab now reads what the Deals tab read (Lifetimo) and the keyless Product Hunt feed; the garden no longer
reads Product Hunt or Podcasts (Podcasts moved to Feeds, covered in ``test_feeds_tab.py``). A guard per thing
that had to leave, so none of it comes back half-removed.
"""

import importlib
import importlib.util
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def _dashboard():
    import src.web.dashboard.app as dashboard

    return dashboard


def _nav_tabs(dashboard) -> list:
    """The tabs of the main bar, read from the app layout."""
    from dash import html

    app = dashboard.app

    def walk(node):
        yield node
        children = getattr(node, "children", None)
        if children is None:
            return
        for child in children if isinstance(children, (list, tuple)) else [children]:
            yield from walk(child)

    layout = app.layout
    layout = layout() if callable(layout) else layout  # drawn per request since T-251; outside one, every tab is there
    return [node for node in walk(layout) if isinstance(getattr(node, "tab_id", None), str) and node.tab_id.startswith("tab-")]


def test_the_deals_tab_is_gone():
    dashboard = _dashboard()

    assert importlib.util.find_spec("src.web.dashboard.components.deals_tab") is None
    assert not (REPO_ROOT / "src/web/dashboard/components/deals_tab.py").exists()
    assert "tab-deals" not in dashboard._TAB_RENDERERS
    assert not [tab for tab in _nav_tabs(dashboard) if tab.tab_id == "tab-deals" or tab.label.startswith("💰")]
    assert not hasattr(dashboard, "register_deals_callbacks")
    assert not hasattr(dashboard, "render_deals_tab")


def test_the_nav_calls_the_tab_shopping_scavenging_and_keeps_the_count():
    dashboard = _dashboard()
    labels = {tab.tab_id: tab.label for tab in _nav_tabs(dashboard)}

    assert labels["tab-scavenging"] == "Shopping + Scavenging"
    assert len(dashboard._TAB_RENDERERS) == 21  # Feeds in, Deals out; Skills & MCPs in (T-141); Precios in (T-145)
    assert set(labels) == set(dashboard._TAB_RENDERERS)  # every tab in the bar renders, and nothing renders that is not in the bar


def test_the_dead_product_hunt_etl_is_gone_with_its_token():
    assert not (REPO_ROOT / "src/etl/news/news_get_producthunt.py").exists()
    assert "PRODUCTHUNT_API_TOKEN" not in (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "PRODUCTHUNT_API_TOKEN" not in (REPO_ROOT / "deployment/deploy.py").read_text(encoding="utf-8")
    offenders = [path for path in (REPO_ROOT / "src").rglob("*.py") if "PRODUCTHUNT_API_TOKEN" in path.read_text(encoding="utf-8", errors="replace")]
    assert offenders == []
    assert (REPO_ROOT / "src/etl/news/news_get_producthunt_radar.py").exists()  # the keyless one stays


def test_the_garden_no_longer_reads_product_hunt():
    from src.services import data_loader

    assert "product_hunt" not in data_loader.KNOWLEDGE_SOURCES_CONFIG
    assert not hasattr(data_loader, "DEALS_SOURCES_CONFIG")  # the Deals tab's config went with it
