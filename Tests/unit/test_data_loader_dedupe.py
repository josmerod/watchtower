"""T-244: the per-source ``dedupe`` option of the shared loader (``src/services/data_loader.py``).

Fixture-based only: files under ``tmp_path``, registries replaced through ``monkeypatch``; no network, no real ``data/``.
"""

import json
from pathlib import Path

import pytest

from src.api import routers
from src.services import data_loader
from src.services.data_loader import deduplicate_items, get_item_dedupe_key, load_data_from_file, registered_dedupe_rule, source_dedupe_rule


def _post(post_id: str) -> dict:
    """A Hacker News item: every one lives at the same address, apart from ``?id=``."""
    return {"title": f"Ask HN: post {post_id}", "url": f"https://news.ycombinator.com/item?id={post_id}"}


def _write(path: Path, items: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items), encoding="utf-8")
    return str(path)


def test_two_items_differing_only_by_the_query_collapse_by_default_and_both_survive_with_the_option():
    posts = [_post("1"), _post("2"), _post("3"), _post("3")]
    assert deduplicate_items(posts) == [posts[0]]  # today's rule, unchanged
    assert deduplicate_items(posts, keep_query=True) == posts[:3]  # a real duplicate (the same id twice) still goes
    assert get_item_dedupe_key(_post("1")) == get_item_dedupe_key(_post("2")) == ("url", "news.ycombinator.com/item")
    assert get_item_dedupe_key(_post("1"), keep_query=True) == ("url", "news.ycombinator.com/item?id=1")
    assert get_item_dedupe_key(_post("1"), keep_query=True) != get_item_dedupe_key(_post("2"), keep_query=True)


def test_a_fragment_never_tells_two_pages_apart_with_or_without_the_option():
    first, second = {"url": "https://example.com/guide#install"}, {"url": "https://example.com/guide#usage"}
    for keep_query in (False, True):
        assert get_item_dedupe_key(first, keep_query=keep_query) == get_item_dedupe_key(second, keep_query=keep_query) == ("url", "example.com/guide")
        assert deduplicate_items([first, second], keep_query=keep_query) == [first]


def test_a_tracking_parameter_is_still_one_page_by_default():
    """The rule the news feeds rely on: the same article served with and without its tracking parameters is one record."""
    plain = {"url": "https://www.example.com/tech/x-5b791cb0"}
    tracked = {"title": "b", "link": "https://example.com/tech/x-5b791cb0?utm_source=rss&utm_medium=feed"}
    assert get_item_dedupe_key(plain) == get_item_dedupe_key(tracked)
    assert deduplicate_items([plain, tracked]) == [plain]


def test_a_title_without_an_address_keeps_the_common_rule_whatever_the_option():
    assert get_item_dedupe_key({"title": "Post 1"}, keep_query=True) == get_item_dedupe_key({"title": "Post 1"})
    assert get_item_dedupe_key({"title": "Post 1"}) != get_item_dedupe_key({"title": "Post 2"})


def test_the_option_is_read_from_the_values_a_registry_may_hold():
    assert source_dedupe_rule({"path": "x.json", "name": "X"}) is None  # absent: the common rule
    assert source_dedupe_rule({"path": "x.json", "name": "X", "dedupe": True}) is None
    assert source_dedupe_rule({"path": "x.json", "name": "X", "dedupe": "keep_query"}) == "keep_query"
    assert source_dedupe_rule({"path": "x.json", "name": "X", "dedupe": False}) is False
    assert source_dedupe_rule({"path": "x.json", "name": "X", "dedupe": "none"}) is None  # a value the loader does not know never switches the rule off


def test_load_data_from_file_follows_the_registered_source(tmp_path, monkeypatch):
    path = tmp_path / "data" / "hn_ask" / "hn_ask_latest.json"
    _write(path, [_post("1"), _post("2")])
    monkeypatch.setattr(data_loader, "KNOWLEDGE_SOURCES_CONFIG", {"hackernews_ask": {"path": str(path), "name": "HN Ask", "dedupe": "keep_query"}})

    assert registered_dedupe_rule(str(path)) == "keep_query"
    assert registered_dedupe_rule(path.as_posix()) == "keep_query"  # the same file, spelled the way Path prints it
    assert registered_dedupe_rule(str(tmp_path / "nowhere.json")) is None  # no source registers it: the common rule
    assert [item["title"] for item in load_data_from_file(str(path))] == ["Ask HN: post 1", "Ask HN: post 2"]  # the tab passes the path, nothing else


def test_an_explicit_rule_wins_over_the_registered_one(tmp_path, monkeypatch):
    path = tmp_path / "data" / "hn_ask" / "hn_ask_latest.json"
    posts = [_post("1"), _post("2"), _post("2")]
    _write(path, posts)
    monkeypatch.setattr(data_loader, "KNOWLEDGE_SOURCES_CONFIG", {"hackernews_ask": {"path": str(path), "name": "HN Ask", "dedupe": False}})
    assert load_data_from_file(str(path)) == posts  # the registry says no dedupe at all
    assert load_data_from_file(str(path), dedupe="keep_query") == posts[:2]
    assert load_data_from_file(str(path), dedupe=True) == [posts[0]]  # the common rule, whatever the registry says


def test_a_file_no_source_registers_keeps_the_common_rule(tmp_path):
    path = tmp_path / "data" / "somewhere" / "items.json"
    posts = [_post("1"), _post("2")]
    _write(path, posts)
    assert load_data_from_file(str(path)) == [posts[0]]  # the default of a source without the option: unchanged
    assert load_data_from_file(str(path), dedupe=False) == posts
    assert load_data_from_file(str(path), dedupe="keep_query") == posts


def test_no_dedupe_gives_the_records_as_written_in_every_shape_the_loader_reads(tmp_path):
    grants = [{"title": "Grant A", "url": "https://portal.example/call", "id": "a"}, {"title": "Grant B", "url": "https://portal.example/call", "id": "b"}, {"title": "Grant B", "url": "https://portal.example/call", "id": "b"}]
    as_list = tmp_path / "list.json"
    as_items = tmp_path / "items.json"
    as_models = tmp_path / "models.json"
    as_articles = tmp_path / "articles.json"
    _write(as_list, grants)
    _write(as_items, {"metadata": {}, "items": grants})
    _write(as_models, {"models": grants})
    _write(as_articles, {"articles": grants})
    for path in (as_list, as_items, as_models, as_articles):
        assert load_data_from_file(str(path), dedupe=False) == grants
        assert load_data_from_file(str(path)) == [grants[0]]  # the common rule keeps one record per address: the two grants share it


def test_every_registry_of_the_loader_is_searched_for_the_option(tmp_path, monkeypatch):
    """A registry added later is honoured without touching the lookup: the search reads every ``*_SOURCES_CONFIG`` of the module."""
    path = tmp_path / "data" / "new" / "new_latest.json"
    _write(path, [_post("1"), _post("2")])
    monkeypatch.setattr(data_loader, "NEW_SOURCES_CONFIG", {"new": {"path": str(path), "name": "New", "dedupe": "keep_query"}}, raising=False)
    assert [item["title"] for item in load_data_from_file(str(path))] == ["Ask HN: post 1", "Ask HN: post 2"]


def test_the_api_honours_the_option_per_source_and_keeps_its_window(tmp_path, monkeypatch):
    """``_load_and_process_items`` dedupes twice: per file, then across the sources of a route. Both follow the option, and ``offset``
    still skips what the former page delivered (T-246)."""
    posts = _write(tmp_path / "data" / "hn_ask" / "hn_ask_latest.json", [_post("1"), _post("2")])
    grants = _write(tmp_path / "data" / "aid" / "grants_latest.json", [{"title": "Grant A", "url": "https://portal.example/call", "id": "a"}, {"title": "Grant B", "url": "https://portal.example/call", "id": "b"}])
    config = {"hackernews_ask": {"path": posts, "name": "HN Ask", "dedupe": "keep_query"}, "grants": {"path": grants, "name": "Grants", "dedupe": False}}
    monkeypatch.setattr(data_loader, "KNOWLEDGE_SOURCES_CONFIG", config)  # the lookup by path reads the registries

    items = routers._load_and_process_items(config)
    assert [(item.category, item.title) for item in items] == [("hackernews_ask", "Ask HN: post 1"), ("hackernews_ask", "Ask HN: post 2"), ("grants", "Grant A"), ("grants", "Grant B")]
    assert [item.title for item in routers._load_and_process_items(config, None, 2, 2)] == ["Grant A", "Grant B"]
    assert routers._load_and_process_items(config, "grants", 1)[0].title == "Grant A"


def test_the_api_still_dedupes_across_two_sources_that_share_an_address(tmp_path, monkeypatch):
    """A record kept by ``dedupe: False`` still counts as seen for the sources after it: the same address in a later source is a duplicate."""
    first = _write(tmp_path / "data" / "one.json", [{"title": "One", "url": "https://portal.example/call", "id": "a"}])
    second = _write(tmp_path / "data" / "two.json", [{"title": "Two", "url": "https://portal.example/call"}, {"title": "Three", "url": "https://portal.example/other"}])
    config = {"one": {"path": first, "name": "One", "dedupe": False}, "two": {"path": second, "name": "Two"}}
    assert [(item.source, item.title) for item in routers._load_and_process_items(config)] == [("One", "One"), ("Two", "Three")]


def test_two_episodes_of_one_program_survive_through_the_registered_option(tmp_path, monkeypatch):
    """Read in production on 2026-12-07: the subtab showed 7,101 of the 7,876 episodes the ETL saved. Three programs give
    every episode the address of the program: AWS Podcast kept 1 of 622, Syntax 905 of 1,057 and This Week in AI 801 of 804."""
    path = tmp_path / "data" / "podcasts" / "podcasts_latest.json"
    episodes = [
        {"title": "Episode 1", "link": "https://shows.example/aws/", "episode_id": "1"},
        {"title": "Episode 2", "link": "https://shows.example/aws/", "episode_id": "2"},
        {"title": "Episode 3", "link": "https://shows.example/other/3", "episode_id": "3"},
    ]
    _write(path, episodes)
    without = {"podcasts": {"path": str(path), "name": "Podcasts"}}
    with_option = {"podcasts": {"path": str(path), "name": "Podcasts", "dedupe": False}}
    assert load_data_from_file(str(path), dedupe=True) == [episodes[0], episodes[2]]  # the common rule keeps one record per address
    monkeypatch.setattr(data_loader, "KNOWLEDGE_SOURCES_CONFIG", without)
    assert load_data_from_file(str(path)) == [episodes[0], episodes[2]]  # the entry as it was until 2026-12-07: what the subtab showed
    monkeypatch.setattr(data_loader, "KNOWLEDGE_SOURCES_CONFIG", with_option)
    assert load_data_from_file(str(path)) == episodes  # the subtab and the API pass the path alone: the registry keeps every episode
    assert [item.title for item in routers._load_and_process_items(with_option)] == ["Episode 1", "Episode 2", "Episode 3"]


def test_the_podcasts_entry_carries_the_option_for_the_subtab_and_the_api():
    """The Feeds tab and the API read one and the same entry."""
    entry = data_loader.KNOWLEDGE_SOURCES_CONFIG["podcasts"]
    assert source_dedupe_rule(entry) is False
    assert data_loader.FEEDS_SOURCES_CONFIG["podcasts"] is entry
    assert registered_dedupe_rule(entry["path"]) is False  # by the path the tab hands over


def test_the_sources_that_need_the_option_carry_it_and_the_others_do_not():
    """Set from the production copy of 2026-12-01: HN Ask kept 1 of 22 records, HN 148 of 150, Good Devs lost 13 to ``?access_token=``
    links; BDNS concessions kept 1 of 100, GVA Oberta 1 of 696, Godella 5 of 543, València 133 of 181, Burjassot 52 of 100, each
    record with an id of its own; the Skills registries list servers, not addresses (Smithery kept 96 of 100); Podcasts, read on
    2026-12-07 (7,101 of 7,876 kept)."""
    with_option = {config_name + ":" + key for config_name, config in _registries().items() for key, source in config.items() if source_dedupe_rule(source) is not None}
    assert with_option == {
        "KNOWLEDGE_SOURCES_CONFIG:hackernews_ask",
        "KNOWLEDGE_SOURCES_CONFIG:gooddevs",
        "KNOWLEDGE_SOURCES_CONFIG:podcasts",
        "FEEDS_SOURCES_CONFIG:podcasts",  # the Feeds tab's Podcasts entry is the Knowledge one itself
        "NEWS_SOURCES_CONFIG:hackernews",
        "FEEDS_SOURCES_CONFIG:hackernews",  # the Feeds tab's HN feed is the News entry itself
        "SPANISH_AID_SOURCES_CONFIG:espana_concesiones",
        "SPANISH_AID_SOURCES_CONFIG:gva_oberta",
        "SPANISH_AID_SOURCES_CONFIG:valencia",
        "SPANISH_AID_SOURCES_CONFIG:godella",
        "SPANISH_AID_SOURCES_CONFIG:burjassot",
        *{f"SKILLS_MCP_SOURCES_CONFIG:{key}" for key in data_loader.SKILLS_MCP_SOURCES_CONFIG},
    }
    assert {source_dedupe_rule(source) for source in data_loader.SKILLS_MCP_SOURCES_CONFIG.values()} == {False}
    assert all(source["dedupe"] == "keep_query" for key, source in data_loader.KNOWLEDGE_SOURCES_CONFIG.items() if key in ("hackernews_ask", "gooddevs"))
    assert all(source["dedupe"] is False for key, source in data_loader.SPANISH_AID_SOURCES_CONFIG.items() if key in ("espana_concesiones", "gva_oberta", "valencia", "godella", "burjassot"))


def _registries() -> dict[str, dict]:
    return {name: value for name, value in vars(data_loader).items() if name.endswith("_SOURCES_CONFIG") and isinstance(value, dict)}


@pytest.mark.parametrize("config_name", sorted(_registries()))
def test_every_dedupe_value_in_the_registries_is_one_the_loader_understands(config_name):
    for key, source in getattr(data_loader, config_name).items():
        assert source.get("dedupe") in (None, False, "keep_query"), f"{config_name}[{key}]"
