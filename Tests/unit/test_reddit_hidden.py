"""Reddit is hidden from the panel and from the API (T-260, the user's answer of 2026-12-16).

Its feeds have answered nothing since 2026-11-17 (429 and then 404), the JSON API answers 403 from both addresses, and the user
has no application to read it with. What stays: the ETL in the cycle, its files on disk and its rows in the freshness watcher,
which keep saying how old they are. What goes: every place that showed them — the «Reddit Tech» and «HypeURLs» subtabs of
Knowledge Garden, the Reddit half of «Open Source» and «XTeink», the community pulse of the Tech Radar, the radar of the public
API and the global search. To bring them back, revert the commit that hid them.
"""

import run_all_etl_orchestrator as orch
from src.api import public as public_api
from src.services.content_search import ARTICLE_COLLECTIONS
from src.services.data_loader import KNOWLEDGE_SOURCES_CONFIG
from src.watchers.data_freshness_watcher import SOURCE_FILES
from src.web.dashboard.components import knowledge_garden_tab, tech_radar_tab

REDDIT_FILES = ("reddit_unified/SelfHosted_latest.json", "reddit_unified/homelab_latest.json", "reddit_unified/reddit_tech_latest.json", "reddit_unified/reddit_opensource_latest.json", "reddit_unified/reddit_news_latest.json", "reddit_unified/reddit_xteink_latest.json", "reddit_unified/reddit_unified_latest.json")


def _keys(definition) -> list[str]:
    keys = definition["keys"]
    return [keys] if isinstance(keys, str) else list(keys)


def test_no_source_of_the_garden_or_of_the_radar_is_reddit() -> None:
    garden_keys = [key for definition in knowledge_garden_tab.KNOWLEDGE_TAB_DEFINITIONS for key in _keys(definition)]
    radar_files = [file for source in tech_radar_tab.RADAR_SOURCES for file in (source.get("files") or [source.get("file")])]
    api_files = [file for source in public_api.RADAR_SOURCES for file in source["files"]]
    search_files = [file for collection in ARTICLE_COLLECTIONS for file in collection["files"]]

    assert not [key for key in garden_keys if "reddit" in key or key == "hypeurls"]
    assert not [path for path in radar_files + api_files + search_files if path.startswith("reddit_unified/")]
    assert not [config["path"] for config in KNOWLEDGE_SOURCES_CONFIG.values() if "reddit_unified" in str(config["path"])]


def test_the_etl_the_files_and_the_rows_of_the_watcher_stay() -> None:
    """Hidden is not retired: the ETL keeps trying in every cycle, and the watcher keeps saying that Reddit answers nothing."""
    assert "src/etl/news/reddit_unified_etl.py" in orch.ETL_SCRIPTS
    watched = {entry["path"] for entry in SOURCE_FILES}
    assert set(REDDIT_FILES) <= watched
