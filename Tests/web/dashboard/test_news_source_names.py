"""What the Fuente column of the News tab shows for an entry whose ``source`` is a key (T-398).

Most readers behind the tab give their entries a ``source`` that is a key: ``arstechnica``, ``techcrunch_main``, and the
feeds of Cloud Updates with ``cloud_`` and the key of the feed (one of them misspelt). The key is data, which the search, the
CSV export and the search service read as it is, so it stays; the column shows the name instead
(``src/web/dashboard/source_names.py``, whose keys ``Tests/unit/test_source_names.py`` checks against the readers).
Fixtures only: the tab's data loader, the trend map and the saved-items file are replaced; no file is read.
"""

import dash
import pytest
from dash import html

from src.web.dashboard import source_names
from src.web.dashboard.components import news_tab as tab
from src.web.dashboard.components import saved_items

_CLOUD = [
    {"title": "Release note of the foundation", "url": "https://example.com/foundation", "source": "cloud_cncc_blog", "published": "2026-12-04T10:00:00Z"},
    {"title": "Release note of the cloud", "url": "https://example.com/cloud", "source": "cloud_aws_whats_new", "published": "2026-12-03T10:00:00Z"},
    {"title": "Release note of the host", "url": "https://example.com/host", "source": "cloud_github_blog", "published": "2026-12-02T10:00:00Z"},
]
_MAGAZINE = {"title": "Release note of a magazine", "url": "https://example.com/magazine", "source": "techcrunch", "published": "2026-12-01T10:00:00Z"}
_FEED_NAMES = ["CNCF Blog", "AWS What's New", "GitHub Blog"]
# The two the column showed raw in production, newest first.
_CHIP = {"title": "A chip reviewed", "url": "https://example.test/chip", "source": "arstechnica", "published": "2026-12-05T10:00:00Z"}
_STARTUP = {"title": "A startup raises", "url": "https://example.test/startup", "source": "techcrunch_main", "published": "2026-12-04T10:00:00Z"}


def _serve(monkeypatch, tmp_path, **sources):
    """Serve the entries given, by source key; every other source is empty."""
    empty = {source: [] for source in tab._ALL_NEWS_SOURCES}
    monkeypatch.setattr(tab, "get_all_news_data", lambda: empty | sources)
    monkeypatch.setattr(tab, "get_trending_items_map", lambda: {})
    monkeypatch.setattr(saved_items, "SAVED_FILE", tmp_path / "saved_items.json")
    saved_items.SAVE_CANDIDATES.clear()


@pytest.fixture
def served(monkeypatch, tmp_path):
    """Serve the Cloud Updates entries and one of another source; every other source is empty."""
    _serve(monkeypatch, tmp_path, cloud_updates=_CLOUD, techcrunch=[_MAGAZINE])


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


def _fuente(results, column):
    """What the Fuente column shows in the table of ``results``, row by row; the table of a global search has the star column first."""
    rows = [node for node in _walk(results) if isinstance(node, html.Tr) and node.children and all(isinstance(cell, html.Td) for cell in node.children)]
    return ["".join(text for text in _walk(row.children[column]) if isinstance(text, str)) for row in rows]


def _sources(results):
    """What the Fuente column shows in the table of a global search, row by row."""
    return _fuente(results, 2)


def _top_tech(*keys):
    """The Top Tech layout over the sources ``keys``, as the tab draws it on load."""
    return tab.create_news_source_tab_content(list(keys), combined_name="Top Tech", with_pagination=True)


def test_top_tech_shows_the_site_of_the_two_keys_it_showed_raw(monkeypatch, tmp_path):
    """Top Tech is born with its table, and its Fuente column showed «arstechnica» and «techcrunch_main» in production."""
    _serve(monkeypatch, tmp_path, arstechnica=[_CHIP], techcrunch=[_STARTUP])

    assert _fuente(_top_tech("techcrunch", "arstechnica"), 1) == ["Ars Technica", "TechCrunch"]


@pytest.mark.parametrize(("raw", "name"), sorted(source_names.SOURCE_NAMES.items()))
def test_the_cell_shows_the_name_of_every_key(raw, name, monkeypatch, tmp_path):
    """One entry carrying each key of the map: in the table Top Tech is born with, in what its controller aggregates, and in the table of a global search."""
    entry = {"title": "Not mapped by anyone", "url": "https://example.test/entry", "source": raw, "published": "2026-12-05T10:00:00Z"}
    _serve(monkeypatch, tmp_path, tldr=[entry])

    assert _fuente(_top_tech("tldr"), 1) == [name]
    assert tab._aggregate_source_articles(["tldr"], tab.get_all_news_data())[0]["source_display_name"] == name
    assert _sources(_global_search()("mapped", "all")) == [name]


def test_a_key_with_no_name_shows_as_it_comes(monkeypatch, tmp_path):
    """A key the map does not know is shown as it comes, where a known one shows its name."""
    entry = {"title": "Not mapped by anyone", "url": "https://example.test/unmapped", "source": "a_key_no_reader_wrote", "published": "2026-12-05T10:00:00Z"}
    _serve(monkeypatch, tmp_path, tldr=[entry])

    assert _fuente(_top_tech("tldr"), 1) == ["a_key_no_reader_wrote"]
    assert _sources(_global_search()("mapped", "all")) == ["a_key_no_reader_wrote"]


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
