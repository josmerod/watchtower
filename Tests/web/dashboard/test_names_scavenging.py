"""What the «Fuente: …» line of a Shopping + Scavenging entry shows when its ``source`` is a key.

The aggregator of Audiobooks and Courses writes the key of its listing as the ``source`` of every entry it gives, and one
of the ETLs of the subtab the name of its module (``audible_releases_etl``): every entry of those subtabs said
«Fuente: <key>» in production. The key is data and stays on the entry; the line shows the name instead
(``src/web/dashboard/source_names.py``, whose keys ``Tests/unit/test_source_names.py`` checks against the writers), and a
search finds the entry by the key and by that name. Fixtures only: the entries are built here, and the one file read is
written under tmp_path.
"""

import json

import pytest
from dash import html

from src.web.dashboard import source_names
from src.web.dashboard.components import scavenging_tab as tab


def _entry(raw: str, number: int = 1) -> dict:
    """An entry of a scavenging file whose ``source`` is ``raw``; ``number`` keeps the links of several entries apart."""
    return {"title": f"An entry {number}", "link": f"https://example.test/entry/{number}", "source": raw, "published": "2026-12-05T10:00:00Z", "category": "any"}


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            yield from _walk(child)


def _fuentes(table) -> list[str | None]:
    """The line under the title of each row of ``table``, in order; ``None`` where a row has none."""
    lines = []
    rows = [node for node in _walk(table) if isinstance(node, html.Tr) and node.children and all(isinstance(cell, html.Td) for cell in node.children)]
    for row in rows:
        line = next((node for node in _walk(row.children[0]) if isinstance(node, html.Div) and getattr(node, "className", None) == "small text-muted"), None)
        lines.append(None if line is None else "".join(text for text in _walk(line) if isinstance(text, str)))
    return lines


@pytest.mark.parametrize(("raw", "name"), sorted(source_names.SOURCE_NAMES.items()))
def test_the_line_shows_the_name_of_every_key(raw, name):
    """One entry carrying each key of the map: the line under its title names its source."""
    assert _fuentes(tab.create_scavenging_table([_entry(raw)])) == [f"Fuente: {name}"]


def test_the_line_shows_the_site_of_the_keys_the_cards_showed_raw():
    """The name of the module of an ETL, the key of a listing of the aggregator and the key of the tracker: each by its name."""
    items = [_entry(raw, number) for number, raw in enumerate(("audible_releases_etl", "ipt", "abtorrents"), 1)]

    assert _fuentes(tab.create_scavenging_table(items)) == ["Fuente: Audible", "Fuente: IPTorrents", "Fuente: ABTorrents"]


def test_a_source_that_is_a_name_already_and_one_nobody_names_show_as_they_come():
    """What the adapters of the tab write as a source is a name already; a key no map names is never worse than before."""
    items = [_entry(raw, number) for number, raw in enumerate(("Epic Games Store (vía Free To Keep)", "Uneed", "a_key_no_reader_wrote"), 1)]

    assert _fuentes(tab.create_scavenging_table(items)) == ["Fuente: Epic Games Store (vía Free To Keep)", "Fuente: Uneed", "Fuente: a_key_no_reader_wrote"]


def test_an_entry_without_a_source_has_no_line():
    assert _fuentes(tab.create_scavenging_table([{"title": "No source", "link": "https://example.test/none", "category": "any"}])) == [None]


def test_the_line_is_found_again_under_a_search():
    """With a search term the line is split into highlight segments; it still reads the same."""
    assert _fuentes(tab.create_scavenging_table([_entry("audible_releases_etl")], "Audible")) == ["Fuente: Audible"]


def test_the_entry_keeps_its_key_and_the_search_still_reads_it():
    """The key is data: the table does not rewrite the entry, and the search of the subtab finds it by the key as before."""
    item = _entry("audible_releases_etl")

    tab.create_scavenging_table([item])

    assert item["source"] == "audible_releases_etl"
    assert tab.filter_content("audible_releases_etl", [item], tab.SEARCHABLE_FIELDS) == [item]


def test_a_file_of_the_aggregator_shows_the_name_and_keeps_the_key(tmp_path, monkeypatch):
    """A file as the aggregator leaves it, read through the registry of the tab: the entries keep their key, the lines say the site."""
    path = tmp_path / "goldigging_scavenging" / "output" / "ipt_entries.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([_entry("ipt", 1), _entry("audible_releases_etl", 2)]), encoding="utf-8")
    monkeypatch.setattr(tab, "SCAVENGING_SOURCES", [{"key": "audiobooks", "label": "Audiobooks", "category": "audiobooks", "paths": [str(path)]}])

    items = tab.get_scavenging_data("audiobooks")

    assert [item["source"] for item in items] == ["ipt", "audible_releases_etl"]
    assert json.loads(path.read_text(encoding="utf-8"))[0]["source"] == "ipt"
    assert _fuentes(tab.create_scavenging_table(items)) == ["Fuente: IPTorrents", "Fuente: Audible"]


def _texts(node) -> str:
    """Every string under ``node``, in order."""
    return "".join(text for text in _walk(node) if isinstance(text, str))


@pytest.mark.parametrize(
    ("raw", "name"),
    [("ipt", "IPTorrents"), ("viajeros_piratas", "Viajeros piratas"), ("humble.dadand.dev", "Humble books"), ("gumroad_scraper", "Gumroad free")],
)
def test_a_search_finds_an_entry_by_the_name_its_card_shows(raw, name):
    """The card says the name where the entry carries the key, and the name is no part of the key: that word finds the entry."""
    records = [_entry(raw, 1), _entry("Product Hunt", 2)]

    assert [item["title"] for item in tab._searched(records, name)] == ["An entry 1"]
    assert [item["title"] for item in tab._searched(records, name.upper())] == ["An entry 1"]
    assert [item["title"] for item in tab._searched(records, raw)] == ["An entry 1"]  # the key still finds it


def test_a_search_keeps_the_order_and_the_fields_it_read_before():
    """A word of a field finds the same entries as before, in their order; a word nobody has finds none."""
    records = [_entry("ipt", number) for number in (1, 2, 3)]

    assert [item["title"] for item in tab._searched(records, "entry")] == ["An entry 1", "An entry 2", "An entry 3"]
    assert tab._searched(records, "nothing here") == []


def test_a_page_counts_what_a_search_finds_by_the_name_of_a_source():
    """Through the page of the subtab: one result for «IPTorrents», and its row keeps the key and says the name."""
    records = [_entry("ipt", 1), _entry("audible_releases_etl", 2)]

    body, _pager, page = tab._scavenging_page(records, "IPTorrents", "scavenging-search-audiobooks", None, "scavenging-search-audiobooks")

    assert page == 1
    assert "1 resultados para «IPTorrents»" in _texts(body)
    assert _fuentes(body) == ["Fuente: IPTorrents"]
    assert [item["source"] for item in records] == ["ipt", "audible_releases_etl"]
