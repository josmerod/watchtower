"""What the Knowledge Garden shows as the source of an entry whose ``source`` is a key.

Lobsters, Dev.to and LessWrong write the key of their registry as the ``source`` of every entry, and Open Source Projects the
host of its site: the Fuente column and the badge of a card showed them as they came (``lobsters``, ``dev.to``). The list of
saved items showed the key of a record saved from the Tech Radar the same way (``lemmy``, ``unraid_forums``). The key is
data, which the search of the subtab reads as it is, so it stays on the entry; the garden shows the name
(``src/web/dashboard/source_names.py``, whose keys ``Tests/unit/test_source_names.py`` checks against the writers).
Fixtures only: the entries are built here and transformed by the repository without a file, and the saved-items file is
replaced.
"""

import json

import dash_bootstrap_components as dbc
import pytest
from dash import html

from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG
from src.web.dashboard import source_names
from src.web.dashboard.components import knowledge_garden_tab as tab
from src.web.dashboard.components import saved_items

# The four sources whose reader writes one key for all its entries: the key, and the name its registry gives the source.
KEYS_OF_THE_SOURCE = [("lobsters", "lobsters", "Lobsters"), ("devto", "dev.to", "Dev.to"), ("lesswrong", "lesswrong", "LessWrong"), ("opensource", "opensourceprojects.dev", "Open Source Projects")]


def _entry(raw, number: int = 1, **fields) -> dict:
    """An entry whose ``source`` is ``raw``; ``number`` keeps the links of several entries apart."""
    return {"title": f"An entry {number}", "url": f"https://example.test/entry/{number}", "source": raw, "published_at": "2026-12-05T10:00:00Z", **fields}


def _loaded(key: str, records: list[dict]) -> list[dict]:
    """What the garden holds for ``key`` once its repository has read ``records``."""
    return tab.KnowledgeGardenRepository("unread.json", KNOWLEDGE_SOURCES_CONFIG[key]["name"]).transform_data(records)


def _serve(monkeypatch, **sources):
    """Serve, per source key, what its repository makes of the records given."""
    data = {key: _loaded(key, records) for key, records in sources.items()}
    monkeypatch.setattr(tab, "get_all_knowledge_data", lambda force_refresh=False: data)


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            yield from _walk(child)


def _text(node) -> str:
    return "".join(text for text in _walk(node) if isinstance(text, str))


def _fuente(content, column: int = 2) -> list[str]:
    """What the column ``column`` of each row of the table in ``content`` shows, row by row; the third one unless said."""
    rows = [node for node in _walk(content) if isinstance(node, html.Tr) and node.children and all(isinstance(cell, html.Td) for cell in node.children)]
    return [_text(row.children[column]) for row in rows]


def test_the_repository_names_the_key_and_leaves_it_on_the_entry():
    """The repository builds ``source_display_name`` once per cache period: the name for a key, and the key stays on the entry."""
    items = _loaded("lobsters", [_entry("lobsters")])

    assert [(item["source"], item["source_display_name"]) for item in items] == [("lobsters", "Lobsters")]


@pytest.mark.parametrize(("raw", "name"), sorted(source_names.SOURCE_NAMES.items()))
def test_the_fuente_column_shows_the_name_of_every_key(monkeypatch, raw, name):
    """One entry carrying each key of the map: the column names its source."""
    _serve(monkeypatch, lobsters=[_entry(raw)])

    assert _fuente(tab._knowledge_view(["lobsters"], display_name="Lobsters")["content"]) == [name]


@pytest.mark.parametrize(("key", "raw", "name"), KEYS_OF_THE_SOURCE)
def test_the_fuente_column_shows_the_name_of_the_key_of_its_source(monkeypatch, key, raw, name):
    """A reader that writes the key of its registry as the source of every entry: the column says what the registry says."""
    _serve(monkeypatch, **{key: [_entry(raw)]})

    assert _fuente(tab._knowledge_view([key], display_name=KNOWLEDGE_SOURCES_CONFIG[key]["name"])["content"]) == [name]


def test_the_card_shows_the_name_on_its_badge(monkeypatch):
    """The card grid reads the same ``source_display_name`` on its badge."""
    _serve(monkeypatch, lesswrong=[_entry("lesswrong")])

    badges = [node for node in _walk(tab._knowledge_view(["lesswrong"], display_name="LessWrong", view="cards")["content"]) if isinstance(node, dbc.Badge)]

    assert [badge.children for badge in badges] == ["LessWrong"]


# The Bootstrap classes that make the browser print a text in a case of its own.
CASE_CLASSES = ("text-lowercase", "text-uppercase", "text-capitalize")


def _classes(node) -> set[str]:
    return set((getattr(node, "className", "") or "").split())


@pytest.mark.parametrize(("key", "raw", "name"), KEYS_OF_THE_SOURCE)
def test_the_badge_of_a_card_keeps_the_case_of_the_name(monkeypatch, key, raw, name):
    """The badge of the grid prints the name as it is written, neither in lower case nor in capitals.

    The badge carried ``text-lowercase`` from T-074, when it held a key: the tree said ``Lobsters`` and the browser printed
    ``lobsters``, the same as before the name came. The text is read from the tree, so the class is what a test can see.
    """
    _serve(monkeypatch, **{key: [_entry(raw)]})

    badges = [node for node in _walk(tab._knowledge_view([key], display_name=KNOWLEDGE_SOURCES_CONFIG[key]["name"], view="cards")["content"]) if isinstance(node, dbc.Badge)]

    assert [(badge.children, sorted(_classes(badge) & set(CASE_CLASSES))) for badge in badges] == [(name, [])]


def test_the_badge_of_a_listings_card_keeps_the_case_too(monkeypatch):
    """The card of «Impresión 3D» reads the site on a badge of its own: the same case."""
    _serve(monkeypatch, printables_popular=[_entry("Printables", 1), _entry("lobsters", 2)])
    articles = tab.get_all_knowledge_data()["printables_popular"]

    badges = [[node for node in _walk(tab._kg_stl_card(article)) if isinstance(node, dbc.Badge)] for article in articles]

    assert [[(badge.children, sorted(_classes(badge) & set(CASE_CLASSES))) for badge in found] for found in badges] == [[("Printables", [])], [("Lobsters", [])]]


def test_the_saved_list_names_the_keys_the_other_tabs_saved(monkeypatch, tmp_path):
    """A record saved from the Tech Radar carries its key as the source, and an old one of the garden too: the list says the name."""
    saved_file = tmp_path / "saved_items.json"
    saved_file.write_text(json.dumps([{"hash": str(number), "title": f"Saved {number}", "url": f"https://example.test/saved/{number}", "source": raw, "tab": "tech_radar"} for number, raw in enumerate(("lobsters", "lemmy", "unraid_forums", "azure_blog", "Lobsters", "a_key_no_reader_wrote"), 1)]), encoding="utf-8")
    monkeypatch.setattr(saved_items, "SAVED_FILE", saved_file)
    monkeypatch.setattr(saved_items, "_saved_stamp", None)

    assert _fuente(tab._render_saved_subtab()) == ["Lobsters", "Lemmy", "Unraid Announcements", "Azure Blog", "Lobsters", "a_key_no_reader_wrote"]


def test_an_entry_that_names_its_feed_keeps_what_its_reader_says(monkeypatch):
    """A file that mixes several feeds: the entry keeps the source its reader wrote, a key no map names included."""
    _serve(monkeypatch, xteink_firmware=[_entry("Duet", 1), _entry("BookFusion Ink", 2)], rss_feeds=[_entry("RSS (Example)", 3)], gooddevs=[_entry("unknown", 4)])

    assert _fuente(tab._knowledge_view(["xteink_firmware"], display_name="XTeink Firmware")["content"]) == ["Duet", "BookFusion Ink"]
    assert _fuente(tab._knowledge_view(["rss_feeds"], display_name="RSS Feeds")["content"]) == ["RSS (Example)"]
    assert _fuente(tab._knowledge_view(["gooddevs"], display_name="Good Devs")["content"]) == ["unknown"]


def test_an_entry_without_a_source_shows_its_source_as_before(monkeypatch):
    """HN Ask writes no ``source``: the entry shows the name of its source, as it always did (the Reddit listings, which wrote none either, left with T-260)."""
    _serve(monkeypatch, hackernews_ask=[{"title": "A question", "url": "https://example.test/item?id=1", "published_at": "2026-12-05T10:00:00Z"}])

    assert _fuente(tab._knowledge_view(["hackernews_ask"], display_name="HN Ask")["content"]) == ["HN Ask"]


def test_the_search_finds_an_entry_by_its_name_and_still_by_its_key(monkeypatch):
    _serve(monkeypatch, opensource=[_entry("opensourceprojects.dev")])

    for term in ("Open Source Projects", "opensourceprojects.dev"):
        view = tab._knowledge_view(["opensource"], search_term=term, display_name="Open Source Projects")

        assert view["total"] == 1
        assert _fuente(view["content"]) == ["Open Source Projects"]


def test_a_repository_of_open_source_projects_is_still_told_by_its_key(monkeypatch):
    """The key is data: a repository of Open Source Projects is told from one of Trendshift by the raw ``source``, which stays."""
    _serve(monkeypatch, opensource=[_entry("opensourceprojects.dev", stars_count=12)], trendshift=[_entry("Trendshift", 2, stars_count=12)])

    for key, shown in (("opensource", "Open Source Projects"), ("trendshift", "Trendshift")):
        view = tab._knowledge_view([key], display_name=KNOWLEDGE_SOURCES_CONFIG[key]["name"])
        articles = tab.get_all_knowledge_data()[key]

        assert [article["source"] for article in articles] == ["opensourceprojects.dev" if key == "opensource" else "Trendshift"]
        assert _fuente(view["content"]) == [shown]


def test_the_sitio_column_of_the_listings_shows_the_site_as_before(monkeypatch):
    """«Impresión 3D» reads the name of its site already (Printables, MakerWorld): the Sitio column changes there for a key only."""
    _serve(monkeypatch, printables_popular=[_entry("Printables", 1), _entry("lobsters", 2)])

    assert _fuente(tab._kg_stl_view(["printables_popular"])["content"]) == ["Printables", "Lobsters"]
    badges = [node for node in _walk(tab._kg_stl_card(tab.get_all_knowledge_data()["printables_popular"][1])) if isinstance(node, dbc.Badge)]
    assert [badge.children for badge in badges] == ["Lobsters"]  # the badge of the card
