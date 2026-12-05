"""What the Fuente column of the News tab shows for an entry whose ``source`` is a key (T-398).

The three feeds of Cloud Updates give their entries a ``source`` that is a key (``cloud_`` and the key of the
feed), and one of the keys is misspelt. The key is data, which the search, the CSV export and the search
service read as it is, so it stays; the column shows the name of the feed instead.
Fixtures only: the tab's data loader, the trend map and the saved-items file are replaced; no file is read.
"""

import dash
import pytest
from dash import html

from src.web.dashboard.components import news_tab as tab
from src.web.dashboard.components import saved_items

_CLOUD = [
    {"title": "Release note of the foundation", "url": "https://example.com/foundation", "source": "cloud_cncc_blog", "published": "2026-12-04T10:00:00Z"},
    {"title": "Release note of the cloud", "url": "https://example.com/cloud", "source": "cloud_aws_whats_new", "published": "2026-12-03T10:00:00Z"},
    {"title": "Release note of the host", "url": "https://example.com/host", "source": "cloud_github_blog", "published": "2026-12-02T10:00:00Z"},
]
_MAGAZINE = {"title": "Release note of a magazine", "url": "https://example.com/magazine", "source": "techcrunch", "published": "2026-12-01T10:00:00Z"}
_FEED_NAMES = ["CNCF Blog", "AWS What's New", "GitHub Blog"]


@pytest.fixture
def served(monkeypatch, tmp_path):
    """Serve the Cloud Updates entries and one of another source; every other source is empty."""
    empty = {source: [] for source in tab._ALL_NEWS_SOURCES}
    monkeypatch.setattr(tab, "get_all_news_data", lambda: empty | {"cloud_updates": _CLOUD, "techcrunch": [_MAGAZINE]})
    monkeypatch.setattr(tab, "get_trending_items_map", lambda: {})
    monkeypatch.setattr(saved_items, "SAVED_FILE", tmp_path / "saved_items.json")
    saved_items.SAVE_CANDIDATES.clear()


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            yield from _walk(child)


def _global_search():
    """The controller of the "🔎 Global" search, as the tab registers it."""
    app = dash.Dash("test-news-source-names")
    tab.register_news_search_callbacks(app)
    return app.callback_map["news-global-results.children"]["callback"].__wrapped__


def _sources(results):
    """What the Fuente column shows in the table of a global search, row by row."""
    rows = [node for node in _walk(results) if isinstance(node, html.Tr) and node.children and all(isinstance(cell, html.Td) for cell in node.children)]
    return ["".join(text for text in _walk(row.children[2]) if isinstance(text, str)) for row in rows]


def test_the_source_column_shows_the_name_of_the_feed_not_its_key(served):
    """The three feeds newest first, then an entry whose source is not a key: that one shows as before."""
    assert _sources(_global_search()("release", "all")) == [*_FEED_NAMES, "techcrunch"]


def test_the_feed_is_found_by_its_name_and_still_by_its_key(served):
    """A search for the name finds the entries of the feed, and one for the misspelt key finds them as before."""
    search = _global_search()

    assert _sources(search("CNCF", "all")) == ["CNCF Blog"]
    assert _sources(search("cncc", "all")) == ["CNCF Blog"]


def test_an_aggregated_entry_keeps_its_key_and_shows_the_name_of_its_feed(served):
    """Top Tech aggregates its sources through the same rule; the entry keeps the key, which the CSV export writes."""
    (newest, *older) = tab._aggregate_source_articles(["cloud_updates"], tab.get_all_news_data())

    assert [entry["source"] for entry in (newest, *older)] == [entry["source"] for entry in _CLOUD]
    assert [entry["source_display_name"] for entry in (newest, *older)] == _FEED_NAMES


def test_an_entry_whose_source_is_not_a_key_shows_it_and_one_without_source_shows_its_source():
    """The rule changes nothing for the other entries: their own source, else the name of their source key."""
    posts = [
        {"title": "A post that names its site", "url": "https://example.com/site", "source": "tldr.tech"},
        {"title": "A post that names nothing", "url": "https://example.com/nothing"},
    ]

    shown = {article["title"]: article["source_display_name"] for article in tab._aggregate_source_articles(["tldr"], {"tldr": posts})}

    assert shown == {"A post that names its site": "tldr.tech", "A post that names nothing": tab._ALL_NEWS_SOURCES["tldr"]["name"]}
