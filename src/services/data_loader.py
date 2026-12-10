"""Shared data loading services for Watchtower Dashboard and API."""

import json
import os
import re
from datetime import UTC, datetime
from typing import Any

from src.utils.datetime_utils import first_of_year_or_month
from src.utils.logging import get_logger
from src.web.dashboard.utils import get_data_path, parse_date_universal

# Configure logging
logger = get_logger(__name__)

# --- Configuration ---

NEWS_SOURCES_CONFIG = {
    "techcrunch": {
        "path": get_data_path("news", "techcrunch_latest.json"),
        "name": "TechCrunch",
    },
    "venturebeat": {
        "path": get_data_path("news", "venturebeat_latest.json"),
        "name": "VentureBeat",
    },
    "google_ai_blog": {
        "path": get_data_path("news", "google_ai_blog_latest.json"),
        "name": "Google AI Blog",
    },
    "arstechnica": {
        "path": get_data_path("news", "arstechnica_latest.json"),
        "name": "Ars Technica",
    },
    "futuretools": {
        "path": get_data_path("futuretools", "futuretoolsnews.json"),
        "name": "FutureTools",
    },
    "bensbites": {
        "path": get_data_path("bensbites", "bensbites_news.json"),
        "name": "Ben's Bites",
    },
    "hackernews": {
        "path": get_data_path("hackernews", "hackernews.json"),
        "name": "Hacker News",
        "dedupe": "keep_query",  # its Ask and Show posts live at news.ycombinator.com/item?id=... (T-244)
    },
    "medium_genai": {
        "path": get_data_path("medium_genai", "medium_genai.json"),
        "name": "Medium GenAI",
    },
    "medium_general": {
        "path": get_data_path("medium_general", "medium_general.json"),
        "name": "Medium",
    },
    "kdnuggets": {
        "path": get_data_path("kdnuggets", "kdnuggets.json"),
        "name": "KDnuggets",
    },
    "meneame_general": {
        "path": get_data_path("meneame", "meneame_general_latest.json"),
        "name": "Meneame General",
    },
    "meneame_tecnologia": {
        "path": get_data_path("meneame", "meneame_tecnologia_latest.json"),
        "name": "Meneame Tech",
    },
    "indiehackers": {
        "path": get_data_path("indie_hackers", "posts.json"),
        "name": "Indie Hackers",
    },
    "kagi_business": {
        "path": get_data_path("kagi_business", "kagi_business.json"),
        "name": "Kagi Business",
    },
    "kagi_science": {
        "path": get_data_path("kagi_science", "kagi_science.json"),
        "name": "Kagi Science",
    },
    "kagi_gaming": {
        "path": get_data_path("kagi_gaming", "kagi_gaming.json"),
        "name": "Kagi Gaming",
    },
    "kagi_ai": {"path": get_data_path("kagi_ai", "kagi_ai.json"), "name": "Kagi AI"},
    "kagi_europe": {
        "path": get_data_path("kagi_europe", "kagi_europe.json"),
        "name": "Kagi Europe",
    },
    "kagi_spain": {
        "path": get_data_path("kagi_spain", "kagi_spain.json"),
        "name": "Kagi Spain",
    },
    "microsiervos": {
        "path": get_data_path("microsiervos", "output", "microsiervos_latest.json"),
        "name": "Microsiervos",
    },
    "spanish_tech": {
        "path": get_data_path("news", "spanish_tech_latest.json"),
        "name": "Spanish Tech (Xataka, Hipertextual, Genbeta)",
    },
    "tldr": {
        "path": get_data_path("tldr", "tldr_news.json"),
        "name": "tldr.tech (Tech/AI/Data)",
    },
    # T-407: NewsAPI.org, the keyed ETL of the cycle. Without WATCHTOWER_API__NEWS_API_KEY no file is written and the
    # source is empty; with the key the file lands where the freshness watcher watches it.
    "newsapi": {
        "path": get_data_path("raw", "newsapi", "newsapi_latest.json"),
        "name": "NewsAPI.org",
    },
}

ARXIV_SOURCES_CONFIG = {
    "hf_trending": {
        "path": get_data_path("arxiv", "hf_daily_papers_latest.json"),
        "name": "🔥 HF Trending",
    },
    "alphaxiv_trending": {
        "path": get_data_path("arxiv", "alphaxiv_trending_latest.json"),
        "name": "alphaXiv Trending",
    },
    "all_arxiv": {
        "path": get_data_path("arxiv", "arxiv_papers_latest.json"),
        "name": "All Papers",
    },
    "machine_learning": {
        "path": get_data_path("arxiv", "arxiv_machine_learning_latest.json"),
        "name": "Machine Learning",
    },
    "computer_vision": {
        "path": get_data_path("arxiv", "arxiv_computer_vision_latest.json"),
        "name": "Computer Vision",
    },
    "nlp": {
        "path": get_data_path("arxiv", "arxiv_natural_language_latest.json"),
        "name": "NLP",
    },
    "neural_networks": {
        "path": get_data_path("arxiv", "arxiv_neural_networks_latest.json"),
        "name": "Neural Networks",
    },
    "robotics": {
        "path": get_data_path("arxiv", "arxiv_robotics_latest.json"),
        "name": "Robotics",
    },
    "reinforcement_learning": {
        "path": get_data_path("arxiv", "arxiv_reinforcement_learning_latest.json"),
        "name": "RL & AI",
    },
    "security": {
        "path": get_data_path("arxiv", "arxiv_security_latest.json"),
        "name": "Security & Privacy",
    },
    "systems_cloud": {
        "path": get_data_path("arxiv", "arxiv_systems_cloud_latest.json"),
        "name": "Systems & Cloud",
    },
    "quantum": {
        "path": get_data_path("arxiv", "arxiv_quantum_latest.json"),
        "name": "Quantum Computing",
    },
    "data_engineering": {
        "path": get_data_path("arxiv", "arxiv_data_engineering_latest.json"),
        "name": "Data Engineering",
    },
}

KNOWLEDGE_SOURCES_CONFIG = {
    # T-130 (2026-11-26): moved here from NEWS_SOURCES_CONFIG — the user reads
    # Lobsters as a dev link-aggregator, next to HN Ask and Dev.to.
    "lobsters": {
        "path": get_data_path("news", "lobsters_latest.json"),
        "name": "Lobsters",
    },
    "opensource": {
        "path": get_data_path("open_source_intelligence", "output", "latest.json"),
        "name": "Open Source Projects",
    },
    "reddit_opensource": {
        "path": get_data_path("reddit_unified", "reddit_opensource_latest.json"),
        "name": "Reddit Open Source",
    },
    "gooddevs": {
        "path": get_data_path("gooddevs", "gooddevs_latest.json"),
        "name": "Good Devs",
        "dedupe": "keep_query",  # links that differ only by an access token are different articles (T-244)
    },
    "podcasts": {
        "path": get_data_path("podcasts", "podcasts_latest.json"),
        "name": "Podcasts",
        # Its subtab is in the Feeds tab since T-131 (2026-11-30) and reads this entry; the API serves the
        # episodes under /api/v1/knowledge-garden?source=podcasts from it too.
        # A program gives many of its episodes one address: with the common rule the subtab showed 7,101 of the
        # 7,876 episodes the ETL saved (AWS Podcast 1 of 622, Syntax 905 of 1,057, This Week in AI 801 of 804; read
        # in production on 2026-12-07). The ETL has already kept one episode per id and per title.
        "dedupe": False,
    },
    # Product Hunt left on 2026-11-30 (T-132): its subtab is in Shopping + Scavenging now and reads the
    # keyless front-page feed; the file this entry read held mock records from May.
    "hackernews_ask": {
        "path": get_data_path("hackernews_ask", "hackernews_ask_latest.json"),
        "name": "HN Ask",
        "dedupe": "keep_query",  # every post at news.ycombinator.com/item?id=... : 22 posts kept as one (T-244)
    },
    "reddit_tech": {
        "path": get_data_path("reddit_unified", "reddit_tech_latest.json"),
        "name": "Reddit Tech",
    },
    "devto": {"path": get_data_path("devto", "devto.json"), "name": "Dev.to"},
    "hypeurls": {"path": get_data_path("reddit_unified", "reddit_news_latest.json"), "name": "HypeURLs"},
    # T-133: the "XTeink" subtab, the posts of the Xteink readers' subreddits with the releases of the third-party firmwares.
    # T-249: "optional" — until the ETL produces the file the source is empty and says so at INFO, where a missing file of any other source is an error.
    "reddit_xteink": {"path": get_data_path("reddit_unified", "reddit_xteink_latest.json"), "name": "Reddit XTeink", "optional": True},
    "xteink_firmware": {"path": get_data_path("xteink", "xteink_firmware_latest.json"), "name": "XTeink Firmware"},
    "lesswrong": {
        "path": get_data_path("lesswrong", "lesswrong_latest.json"),
        "name": "LessWrong",
    },
    "substack": {
        "path": get_data_path("substack", "output", "latest.json"),
        "name": "Substack",
    },
    # T-134: trendshift.io daily ranking, one record per repository.
    "trendshift": {
        "path": get_data_path("github", "trendshift_daily_latest.json"),
        "name": "Trendshift",
    },
    # T-224: the weekly and monthly rankings, one key per period; the Trendshift subtab switches between the three.
    "trendshift_weekly": {
        "path": get_data_path("github", "trendshift_weekly_latest.json"),
        "name": "Trendshift (semanal)",
    },
    "trendshift_monthly": {
        "path": get_data_path("github", "trendshift_monthly_latest.json"),
        "name": "Trendshift (mensual)",
    },
    # T-152: printable models, one key per site and listing; the "Impresión 3D" subtab switches between the two listings.
    "printables_popular": {"path": get_data_path("stl", "printables_popular_latest.json"), "name": "Printables (populares)"},
    "printables_newest": {"path": get_data_path("stl", "printables_newest_latest.json"), "name": "Printables (nuevos)"},
    "makerworld_popular": {"path": get_data_path("stl", "makerworld_popular_latest.json"), "name": "MakerWorld (populares)"},
    "makerworld_newest": {"path": get_data_path("stl", "makerworld_newest_latest.json"), "name": "MakerWorld (nuevos)"},
    "rss_feeds": {
        "path": get_data_path("rss_feeds", "output", "latest.json"),
        "name": "RSS Feeds",
    },
}

# --- Feeds (T-131, 2026-11-30) ---
# The reading feeds, one subtab of the Feeds tab each. The first ones stay in NEWS_SOURCES_CONFIG as well:
# the API serves them as news and the trends ETL scans them there.
FEEDS_SOURCES_CONFIG = {
    "hackernews": NEWS_SOURCES_CONFIG["hackernews"],
    "medium_general": NEWS_SOURCES_CONFIG["medium_general"],
    "indiehackers": NEWS_SOURCES_CONFIG["indiehackers"],
    "medium_genai": NEWS_SOURCES_CONFIG["medium_genai"],
    "kagi_science": NEWS_SOURCES_CONFIG["kagi_science"],
    "kagi_gaming": NEWS_SOURCES_CONFIG["kagi_gaming"],
    "podcasts": KNOWLEDGE_SOURCES_CONFIG["podcasts"],
}

GAMES_SOURCES_CONFIG = {
    "deals": {
        "path": get_data_path("games", "deals.json"),
        "name": "Game Deals",
    },
    "bundles": {
        "path": get_data_path("games", "bundles.json"),
        "name": "Game Bundles",
    },
    "trending": {
        "path": get_data_path("games", "itchio_trending.json"),
        "name": "Trending Games",
    },
    # Price trackers (T-139, T-140)
    "eshop_jp": {
        "path": get_data_path("games", "eshop_jp_deals.json"),
        "name": "eShop JP Sales",
    },
    "key_shops": {
        "path": get_data_path("games", "key_shop_deals.json"),
        "name": "Key Shop Deals",
    },
    "gift_cards": {
        "path": get_data_path("games", "gift_card_deals.json"),
        "name": "Gift Card Deals",
    },
}

# --- Skills & MCPs (T-141, 2026-12-01) ---
# The rankings of the Skills & MCPs tab: one subtab per source, one key per file. skills.sh and Linkly have a
# ranking per period, which their subtabs switch between with buttons. Every ETL rewrites its file on each cycle
# as long as the source answers (none needs a key), and keeps the last good file when it does not. Linkly
# publishes under CC BY 4.0: its two lists carry the credit the tab shows next to their rows.
SKILLS_MCP_SOURCES_CONFIG = {
    "skills_sh_trending": {
        "path": get_data_path("skills_mcp", "skills_sh_trending_latest.json"),
        "name": "skills.sh Trending (24 h)",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
    "skills_sh_hot": {
        "path": get_data_path("skills_mcp", "skills_sh_hot_latest.json"),
        "name": "skills.sh Hot",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
    "skills_sh_all_time": {
        "path": get_data_path("skills_mcp", "skills_sh_all_time_latest.json"),
        "name": "skills.sh All time",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
    "linkly_best_skills": {
        "path": get_data_path("skills_mcp", "linkly_best_skills_latest.json"),
        "name": "Linkly Best 100 skills",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
        "credit": "Best Skills by Linkly AI",
        "credit_url": "https://github.com/LinklyAI/best-skills",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
    },
    "linkly_top_repos": {
        "path": get_data_path("skills_mcp", "linkly_top_repos_latest.json"),
        "name": "Linkly Top skill repositories",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
        "credit": "Best Skills by Linkly AI",
        "credit_url": "https://github.com/LinklyAI/best-skills",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
    },
    "smithery_servers": {
        "path": get_data_path("skills_mcp", "smithery_servers_latest.json"),
        "name": "Smithery servers by use count",
        "dedupe": False,  # a ranking lists servers, not addresses: two servers of one repository, one address (T-244)
    },
    "mcpso_top_servers": {
        "path": get_data_path("skills_mcp", "mcpso_top_servers_latest.json"),
        "name": "mcp.so Top 100 servers",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
    "github_mcp_registry": {
        "path": get_data_path("skills_mcp", "github_mcp_registry_latest.json"),
        "name": "GitHub MCP Registry by stars",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
    "artifacta_top_servers": {
        "path": get_data_path("skills_mcp", "artifacta_top_servers_latest.json"),
        "name": "Artifacta Top 100 servers",
        "dedupe": False,  # a ranking lists servers, not addresses (T-244)
    },
}

BENCHMARKS_SOURCES_CONFIG = {
    "overall": {
        "path": get_data_path("benchmarks", "bridgebench_overall.json"),
        "name": "Overall Rankings",
    },
    "security": {
        "path": get_data_path("benchmarks", "bridgebench_security.json"),
        "name": "Security Benchmark",
    },
    "reasoning": {
        "path": get_data_path("benchmarks", "bridgebench_reasoning.json"),
        "name": "Reasoning Benchmark",
    },
}

# --- AI Platform Models ---

AI_PLATFORMS_SOURCES_CONFIG = {
    "replicate": {
        "path": get_data_path("ai_platforms", "replicate_explore_latest.json"),
        "name": "Replicate Models",
    },
}

# --- Expanded Intelligence (GitHub, StackExchange, OpenAlex, etc.) ---

EXPANDED_SOURCES_CONFIG = {
    # "date_field" is one name: the field that dates a record of a source whose own name for it no reader looks for (T-307). The record's
    # date is read from that field when it holds a value, else from the usual fields in their order (``SORTABLE_DATE_FIELDS``).
    "github_analytics": {
        "path": get_data_path("github_analytics", "output", "github_analytics_latest.json"),
        "name": "GitHub Trending",
        "date_field": "pushed_at",  # its last push: created_at is the day the repository was born
    },
    "stackexchange": {
        "path": get_data_path("stackexchange", "output", "stackexchange_latest.json"),
        "name": "Stack Exchange",
        "date_field": "last_activity_at",
    },
    "openalex": {
        "path": get_data_path("openalex", "output", "openalex_latest.json"),
        "name": "OpenAlex Research",
    },
    "package_registry": {
        "path": get_data_path("package_registry", "output", "packages_latest.json"),
        "name": "Package Registry",
        # The update: a crate of crates.io by the ``updated_at`` the source brings (by the usual fields, by its creation, which says
        # nothing about why it is listed); a package of npm or of PyPI carries nothing there and goes on to ``published_at``. The limit of
        # one name: a record carrying both is dated by its update, and no fetcher builds one; the rows of npm and of PyPI of a file
        # written before the model kept ``None`` in ``updated_at`` carry the clock of the run in it, and are dated by it until the next
        # run of the ETL rewrites the file.
        "date_field": "updated_at",
    },
    "kaggle": {
        "path": get_data_path("kaggle", "output", "kaggle_latest.json"),
        "name": "Kaggle Datasets",
        "date_field": "last_updated",
    },
}

# --- Spanish Public Aid (T-142) ---
# One file per portal, written by one ETL of src/etl/spanish_public_aid/. Every record carries its
# "territory" (see AidTerritory) and its "source_name"; "name" here labels the file for the API.
# The dashboard tab, /api/v1/spanish-aid and the freshness watcher all read this registry's files.

SPANISH_AID_SOURCES_CONFIG = {
    "espana_convocatorias": {
        "path": get_data_path("spanish_public_aid", "output", "bdns_convocatorias_latest.json"),
        "name": "BDNS · Convocatorias de la Administración del Estado",
        "territory": "espana",
    },
    "espana_concesiones": {
        "path": get_data_path("spanish_public_aid", "output", "bdns_concesiones_latest.json"),
        "name": "BDNS · Subvenciones concedidas por la Administración del Estado",
        "territory": "espana",
        "dedupe": False,  # a grant's address is its call's page, shared by every grant of that call (T-244)
    },
    "gva_oberta": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_comunidad_valenciana_latest.json"),
        "name": "GVA Oberta · Subvenciones concedidas",
        "territory": "comunidad_valenciana",
        "dedupe": False,  # each grant has an id of its own; several share the address of their call and beneficiary (T-244)
    },
    "gva_convocatorias": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_gva_convocatorias_latest.json"),
        "name": "BDNS · Convocatorias de la Generalitat Valenciana",
        "territory": "comunidad_valenciana",
    },
    "labora": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_labora_latest.json"),
        "name": "LABORA · Ayudas de fomento del empleo",
        "territory": "comunidad_valenciana",
    },
    "valencia": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_valencia_latest.json"),
        "name": "Ajuntament de València · Subvenciones",
        "territory": "valencia",
        "dedupe": False,  # each record has an id of its own; a grant shares the address of its call (T-244)
    },
    "godella": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_godella_latest.json"),
        "name": "Ajuntament de Godella · Subvenciones",
        "territory": "godella",
        "dedupe": False,  # each record has an id of its own; the grants of a notice share its address (T-244)
    },
    "burjassot": {
        "path": get_data_path("spanish_public_aid", "output", "spanish_public_aid_burjassot_latest.json"),
        "name": "Ajuntament de Burjassot · Subvenciones (BDNS)",
        "territory": "burjassot",
        "dedupe": False,  # each record has an id of its own; a grant shares the address of its call (T-244)
    },
}

# --- Cloud Provider Updates ---

CLOUD_UPDATES_SOURCES_CONFIG = {
    "cloud_updates": {
        "path": get_data_path("cloud_updates", "cloud_updates_latest.json"),
        "name": "Cloud Updates (AWS, CNCF, GitHub)",
    },
}

# --- Valencia Local Feeds ---

VALENCIA_LOCAL_SOURCES_CONFIG = {
    "valencia_local": {
        "path": get_data_path("valencia_local", "valencia_local_latest.json"),
        "name": "Valencia Local (20minutos CV, Metro VLC)",
    },
}

# --- Shared Logic ---


def _normalize_dedupe_text(value: Any, keep_query: bool = False) -> str:
    """Normalize text/URLs for lightweight display-time deduplication.

    A ``#fragment`` never tells two pages apart. Neither does the ``?query`` by default: ``utm_source`` and
    friends are one page under many addresses. ``keep_query`` keeps it, for the sources whose records differ
    only by it (``item?id=``).
    """
    if value is None:
        return ""

    normalized = str(value).strip().lower()
    normalized = re.sub(r"^https?://(www\.)?", "", normalized)
    normalized = re.sub(r"#.*$" if keep_query else r"[#?].*$", "", normalized)
    normalized = normalized.rstrip("/")
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized


def get_item_dedupe_key(item: dict[str, Any], keep_query: bool = False) -> tuple[str, str] | None:
    """Return a stable key for exact/near-exact duplicate feed items.

    Prefer URL because titles can legitimately repeat in sources such as travel deals.
    Fall back to title only when there is no URL-like field. ``keep_query`` keeps the
    query string in the key (see ``_normalize_dedupe_text``).
    """
    url = _normalize_dedupe_text(item.get("url") or item.get("link") or item.get("html_url") or item.get("website"), keep_query)
    if url:
        return ("url", url)

    title = _normalize_dedupe_text(item.get("title") or item.get("name") or item.get("full_name") or item.get("model"), keep_query)
    if title:
        return ("title", title)

    return None


# The per-source rule of the ``*_SOURCES_CONFIG`` registries, key "dedupe" (T-244), measured on the production
# copy of 2026-12-01:
#   absent        -> the common rule of ``deduplicate_items``: one record per address, ``?...`` and ``#...`` left out
#   "keep_query"  -> the same rule with the query string kept, for the sources whose records differ only by it:
#                    HN Ask kept 1 of its 22 posts (news.ycombinator.com/item?id=...), HN 148 of 150, Good Devs lost
#                    13 links that differ by an access token
#   False         -> no dedupe at all, the records as written, for the sources whose identity is not their address:
#                    BDNS concessions kept 1 of 100 and Godella 5 of 543 (a call's page is the address of every grant
#                    it funded; each record has an id of its own), the Skills rankings 96 of 100 (a registry lists
#                    servers, not addresses), Podcasts 7,101 of 7,876 (a program's episodes share its address; each
#                    one has an episode id of its own; read on 2026-12-07)
DedupeRule = bool | str | None  # None: the common rule; True: the common rule whatever the registry says


def source_dedupe_rule(source: dict[str, Any]) -> bool | str | None:
    """The ``dedupe`` option of one registry entry, validated: the common rule when it is absent or says something else."""
    rule = source.get("dedupe")
    return rule if rule is False or rule == "keep_query" else None


def registered_dedupe_rule(file_path: str) -> bool | str | None:
    """The ``dedupe`` option of the registered source whose file is ``file_path``; the common rule when no source registers it.

    Every ``*_SOURCES_CONFIG`` of this module is searched by file, so the tabs that pass a path and nothing
    else follow the option without a change, and a registry added later is honoured just the same.
    """
    target = os.path.normcase(os.path.abspath(file_path))
    for name, value in list(globals().items()):
        if name.endswith("_SOURCES_CONFIG") and isinstance(value, dict):
            for source in value.values():
                if isinstance(source, dict) and "path" in source and os.path.normcase(os.path.abspath(source["path"])) == target:
                    return source_dedupe_rule(source)
    return None


def deduplicate_items(items: list[dict[str, Any]], keep_query: bool = False) -> list[dict[str, Any]]:
    """Remove duplicate feed items while preserving first-seen order.

    This is intentionally conservative: URL matches are removed across the board;
    title-only matches are only used when an item has no URL at all. That avoids
    collapsing legitimate repeated titles with different links/prices. ``keep_query``
    keeps the query string in a link's identity (see ``_normalize_dedupe_text``).
    """
    seen: set[tuple[str, str]] = set()
    deduped: list[dict[str, Any]] = []
    removed = 0

    for item in items:
        key = get_item_dedupe_key(item, keep_query)
        if key and key in seen:
            removed += 1
            continue
        if key:
            seen.add(key)
        deduped.append(item)

    if removed:
        logger.info("Deduplicated %s duplicate items from %s loaded records", removed, len(items))

    return deduped


def load_data_from_file(file_path: str, dedupe: DedupeRule = None) -> list[dict[str, Any]]:
    """Loads items from a JSON file, handling various formats.

    ``dedupe`` decides what happens to duplicate records: ``None`` (the default) follows the ``dedupe`` option of
    the source registered for this file, which is the common rule for a file no source registers; ``"keep_query"``
    applies the common rule keeping the query string; ``False`` returns the records as written.
    """
    rule: DedupeRule = registered_dedupe_rule(file_path) if dedupe is None else dedupe

    def deduped(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return records if rule is False else deduplicate_items(records, keep_query=rule == "keep_query")

    try:
        if not os.path.exists(file_path):
            # logger.warning(f"File not found: {file_path}")
            return []

        with open(file_path, encoding="utf-8") as f:
            data = json.load(f)

        # Ensure data is a list of records
        if isinstance(data, dict):
            if "articles" in data and isinstance(data["articles"], list):
                return deduped(data["articles"])
            elif "items" in data and isinstance(data["items"], list):
                return deduped(data["items"])
            elif "models" in data and isinstance(data["models"], list):
                return deduped(data["models"])
            # Single item heuristic
            elif all(k in data for k in ["title", "url"]):
                return [data]
            else:
                logger.warning(f"Data in {file_path} is a dict but not a recognized list structure.")
                return []
        elif isinstance(data, list):
            return deduped(data)
        else:
            logger.warning(f"Data in {file_path} is not a list or dict. Type: {type(data)}")
            return []

    except json.JSONDecodeError:
        logger.warning(f"Could not decode JSON from {file_path}")
        return []
    except Exception as e:
        logger.error(f"Error loading data from {file_path}: {e}")
        return []


def parse_date(date_str: Any) -> datetime | None:
    """Wrapper around universal date parser."""
    return parse_date_universal(date_str, "DataLoader")


# The fields that date a record, in the order the readers try them. The Knowledge Garden keeps the same order
# (``_KG_DATE_FIELDS``) so its NUEVO badge agrees with the sort.
SORTABLE_DATE_FIELDS = (
    "published_at",
    "published",
    "published_date",
    "publication_date",
    "created_at",
    "created_utc",
    "updated_at",
    "updated",
    "time",
    "pubDate",
    "release_date",
    "fetched_at",
    "extracted_at",
    "first_seen",
    "first_seen_date",
    "date",
)


def _date_text(article: dict[str, Any], date_field: str | None) -> Any:
    """The value that dates the record: ``date_field``, or else the first of the usual fields that is set."""
    value = article.get(date_field) if date_field else None
    return value if value else next((article.get(field) for field in SORTABLE_DATE_FIELDS if article.get(field)), None)


def get_sortable_date(article: dict[str, Any], date_field: str | None = None) -> datetime:
    """Get a sortable datetime object from an article dictionary.

    ``date_field`` is the field that dates the records of a source whose own name for it is none of the usual ones:
    a Stack Exchange question by its last activity, a trending repository by its last push — its creation date says
    nothing about why it trends (T-307). The usual fields are tried when it is empty or missing.
    """
    parsed = parse_date(_date_text(article, date_field))
    return parsed if parsed else datetime.min.replace(tzinfo=UTC)


def format_article_date(article: dict[str, Any], date_field: str | None = None) -> str:
    """Formats the date for display; ``date_field`` as in ``get_sortable_date``.

    A record dated by a month, or by a year alone, is shown as it came ("2026-11", "2026"): its first instant is how
    it sorts, not a day and an hour the record named.
    """
    text = str(_date_text(article, date_field) or "").strip()
    if first_of_year_or_month(text) is not None:
        return text
    parsed_dt = get_sortable_date(article, date_field)
    if parsed_dt == datetime.min.replace(tzinfo=UTC):
        return "Sin fecha"
    return parsed_dt.strftime("%Y-%m-%d %H:%M UTC")
