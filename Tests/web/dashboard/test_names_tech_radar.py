"""What the Tech Radar keeps as the source of an entry whose star is saved from the "🔄 Todos" feed.

The row of the unified feed is badged with the label of its file (``☁️ Azure Blog``) or, for «Mi stack», with the repository
of the release. The record the star saves took the ``source`` of the entry first, and most readers write a key there: the
list of saved items of the Knowledge Garden showed ``azure_blog``, ``phoronix`` and ``wired`` in place of those labels. The
key is data and stays on the entry; the saved record carries the name ``src/web/dashboard/source_names.py`` knows for it,
else the label of its row (``src/web/dashboard/source_names.py``'s keys are checked against the writers by
``Tests/unit/test_source_names.py``).

Fixtures only: the records are built here and given to the feed as its callback gives it what the files hold; the
saved-items file lives under tmp_path.
"""

import dash_bootstrap_components as dbc
import pytest
from dash import html

from src.etl.analytics import weekly_digest_etl
from src.web.dashboard import source_names
from src.web.dashboard.components import saved_items
from src.web.dashboard.components import tech_radar_tab as tab


def _file(key: str) -> str:
    """The file of the radar source ``key``, as ``RADAR_SOURCES`` names it."""
    return next(source for source in tab.RADAR_SOURCES if source["key"] == key)["file"]


def _entry(raw: str | None = None, number: int = 1, **fields) -> dict:
    """An entry dated so that it sorts; its ``source`` is ``raw`` when it carries one."""
    return {"title": f"An entry {number}", "link": f"https://example.test/entry/{number}", "published": "2026-12-05T10:00:00Z", **({"source": raw} if raw is not None else {}), **fields}


def _serve(tmp_path, monkeypatch):
    """The stars read and write a saved-items file under tmp_path, never the real one."""
    monkeypatch.setattr(saved_items, "SAVED_FILE", tmp_path / "garden" / "saved_items.json")
    monkeypatch.setattr(saved_items, "_saved_stamp", None)
    saved_items.SAVE_CANDIDATES.clear()


def _walk(node):
    yield node
    children = getattr(node, "children", None)
    if children is not None:
        for child in children if isinstance(children, (list, tuple)) else [children]:
            yield from _walk(child)


def _text(node) -> str:
    return "".join(text for text in _walk(node) if isinstance(text, str))


def _feed(files: dict[str, list[dict]]) -> html.Div:
    """The "🔄 Todos" feed over records given per file, built as its callback builds it over what the files hold."""
    return tab._render_unified_feed(all_data=files)


def _star(feed) -> dict[str, str]:
    """Toggle the star of every row of ``feed`` as the browser does; what was saved, by title: the source of the record."""
    buttons = [node for node in _walk(feed) if isinstance(node, dbc.Button) and isinstance(getattr(node, "id", None), dict) and node.id.get("type") == tab.TECH_RADAR_SAVE_BTN_TYPE]
    for button in buttons:
        assert saved_items.toggle_response(button.id["hash"])[0] == "★"
    return {record["title"]: record["source"] for record in saved_items.load_saved()}


def _badges(feed) -> dict[str, str]:
    """What the badge of each row says, by the title of the row."""
    rows = [node for node in _walk(feed) if isinstance(node, html.Li)]
    return {_text(next(node for node in _walk(row) if isinstance(node, html.A))): _text(next(node for node in _walk(row) if isinstance(node, dbc.Badge))) for row in rows}


@pytest.mark.parametrize(("raw", "name"), sorted(source_names.SOURCE_NAMES.items()))
def test_the_saved_record_shows_the_name_of_every_key(tmp_path, monkeypatch, raw, name):
    """One entry carrying each key of the map: the record its star saves names its source."""
    _serve(tmp_path, monkeypatch)

    assert _star(_feed({_file("azure_blog"): [_entry(raw)]})) == {"An entry 1": name}


def test_the_saved_record_names_the_three_keys_the_garden_showed_raw(tmp_path, monkeypatch):
    """The three the list of saved items of the garden showed as they came."""
    _serve(tmp_path, monkeypatch)
    files = {_file("azure_blog"): [_entry("azure_blog", 1)], _file("phoronix"): [_entry("phoronix", 2)], _file("wired"): [_entry("wired", 3)]}

    assert _star(_feed(files)) == {"An entry 1": "Azure Blog", "An entry 2": "Phoronix", "An entry 3": "Wired"}


def test_a_key_no_map_names_does_not_replace_the_label_of_its_file(tmp_path, monkeypatch):
    """A key nobody names, and an entry without one: the record takes the label of its file, without the icon; the badge of the row is as before."""
    _serve(tmp_path, monkeypatch)
    feed = _feed({_file("azure_blog"): [_entry("a_key_no_map_names", 1), _entry(None, 2)], _file("xataka"): [_entry("another_key", 3)]})

    assert _star(feed) == {"An entry 1": "Azure Blog", "An entry 2": "Azure Blog", "An entry 3": "Xataka"}
    assert _badges(feed) == {"An entry 1": "☁️ Azure Blog", "An entry 2": "☁️ Azure Blog", "An entry 3": "🇪🇸 Xataka"}


def test_a_release_keeps_its_repository_as_its_source(tmp_path, monkeypatch):
    """«Mi stack» badges each row with its repository, which says more than its file does: the record keeps that label."""
    _serve(tmp_path, monkeypatch)
    release = {"title": "A release", "link": "https://example.test/release/1", "published": "2026-12-05T10:00:00Z", "source": "github_releases", "repo": "n8n"}
    feed = _feed({_file("mi_stack"): [release]})

    assert _star(feed) == {"A release": "n8n"}
    assert _badges(feed) == {"A release": "n8n"}


def test_the_entry_is_not_rewritten(tmp_path, monkeypatch):
    """The key is data: the feed hands the star a copy, and the entry keeps its ``source`` and gains nothing."""
    _serve(tmp_path, monkeypatch)
    entry = _entry("azure_blog")

    _star(_feed({_file("azure_blog"): [entry]}))

    assert entry["source"] == "azure_blog" and "source_display_name" not in entry


def test_a_record_that_already_names_its_source_keeps_it(tmp_path, monkeypatch):
    """An entry that arrives with a ``source_display_name`` keeps the name: what its reader computed stands."""
    _serve(tmp_path, monkeypatch)

    assert _star(_feed({_file("azure_blog"): [{**_entry("azure_blog"), "source_display_name": "A name of its own"}]})) == {"An entry 1": "A name of its own"}


def test_the_label_of_kdnuggets_is_spelled_as_its_site_spells_it():
    """The badge and the dropdown of the radar said «KDNuggets»; News and the registry say «KDnuggets»: one spelling."""
    label = next(source["label"] for source in tab.RADAR_SOURCES if source["key"] == "kdnuggets")

    assert label.split(" ", 1)[-1] == source_names.SOURCE_NAMES["kdnuggets.com"] == "KDnuggets"


def test_the_digest_names_kdnuggets_as_the_radar_does():
    """The weekly digest keeps its own copy of the labels of the radar: one spelling in both."""
    radar = next(source["label"] for source in tab.RADAR_SOURCES if source["key"] == "kdnuggets").split(" ", 1)[-1]
    digest = next(source["label"] for source in weekly_digest_etl.RADAR_FILES if source["key"] == "kdnuggets")

    assert digest == radar == "KDnuggets"
