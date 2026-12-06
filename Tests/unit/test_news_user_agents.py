"""Each reader of ``news`` asks under the name the table gives, and the name is the project's own wherever the source allows it.

A request says who asks. Watchtower asks as what it is: ``WATCHTOWER_USER_AGENT``, a machine with a name and an address to
write to, not a browser (T-336). Sixteen readers of ``news`` and the shared reader of feeds send it since T-396. The others
still said they were Chrome 120 on Windows (``SCRAPER_DEFAULT_USER_AGENT``), or carried the name of a browser and the word
Watchtower next to it (``SCRAPER_BRANDED_USER_AGENT``). On 2026-12-06 (T-406) each feed of the nineteen was asked for twice,
six seconds apart, once under the agent of its module and once under the project's: sixteen readers got the same answer under
both (the same status, and the same body or the same bytes and entries), and now send the project's. Two readers keep the agent
they had, and ``ASKING_AS`` says why.

This guard reads the syntax tree of every module of the package, the subpackage of Valencia included: the agent constant a module imports from ``src.constants.etl`` is the one the table gives. A module that names two of them fails, a module outside the table that names one fails, and an
entry whose module no longer names its constant fails: the table cannot rot. What a module sends is run by the tests of the
module, where they double the request.

The sources of Valencia were outside the census of T-406, which walked the top folder alone: three named a constant and
asked as Chrome 120, and the other fourteen gave ``fetch_page`` no agent, so they asked as its default. On 2026-12-06 each
of the seventeen was asked for twice, six seconds apart, under both agents, and each gave the same records (T-418):
Eventbrite 15 events, Meetup 8 and Visit València 6 of the month of December. The three send the project's own since
then, and ``fetch_page()`` takes it as its default for the rest.

Not this guard's: the sixty modules outside ``news`` that still name the browser's constant, one by one with their source.
"""

import ast
from pathlib import Path

NEWS = Path(__file__).resolve().parents[2] / "src" / "etl" / "news"
AGENTS = ("WATCHTOWER_USER_AGENT", "SCRAPER_DEFAULT_USER_AGENT", "SCRAPER_BRANDED_USER_AGENT")

# The agent each module imports from ``src.constants.etl``. A module of a subpackage is keyed by its path under ``news``.
ASKING_AS = {
    # The project's own.
    "_feed.py": "WATCHTOWER_USER_AGENT",
    "news_get_azure_blog.py": "WATCHTOWER_USER_AGENT",
    "news_get_bensbites.py": "WATCHTOWER_USER_AGENT",
    "news_get_cloud_updates.py": "WATCHTOWER_USER_AGENT",
    "news_get_futuretools.py": "WATCHTOWER_USER_AGENT",
    "news_get_hn_frontpage.py": "WATCHTOWER_USER_AGENT",
    "news_get_indiehackers.py": "WATCHTOWER_USER_AGENT",
    "news_get_lemmy.py": "WATCHTOWER_USER_AGENT",
    "news_get_lobsters.py": "WATCHTOWER_USER_AGENT",
    "news_get_medium.py": "WATCHTOWER_USER_AGENT",
    "news_get_mit_techreview.py": "WATCHTOWER_USER_AGENT",
    "news_get_phoronix.py": "WATCHTOWER_USER_AGENT",
    "news_get_podcasts.py": "WATCHTOWER_USER_AGENT",
    "news_get_producthunt_radar.py": "WATCHTOWER_USER_AGENT",
    "news_get_selfhosted.py": "WATCHTOWER_USER_AGENT",
    "news_get_spanish_tech.py": "WATCHTOWER_USER_AGENT",
    "news_get_sth.py": "WATCHTOWER_USER_AGENT",
    "news_get_techcrunch.py": "WATCHTOWER_USER_AGENT",
    "news_get_unraid_forums.py": "WATCHTOWER_USER_AGENT",
    "news_get_valencia_local.py": "WATCHTOWER_USER_AGENT",
    "news_get_verge_ai.py": "WATCHTOWER_USER_AGENT",
    "news_get_wired.py": "WATCHTOWER_USER_AGENT",
    "news_get_xataka.py": "WATCHTOWER_USER_AGENT",
    "xteink_firmware_etl.py": "WATCHTOWER_USER_AGENT",
    "valencia_events/sources/eventbrite.py": "WATCHTOWER_USER_AGENT",  # the same 15 events under both agents (2026-12-06)
    "valencia_events/sources/meetup.py": "WATCHTOWER_USER_AGENT",  # the same 8 events under both agents (2026-12-06)
    "valencia_events/sources/visitvalencia.py": "WATCHTOWER_USER_AGENT",  # the same 6 events of the month under both agents (2026-12-06)
    "valencia_events/http.py": "WATCHTOWER_USER_AGENT",  # the default of fetch_page(): the fourteen sources that give no agent ask under it
    # Keep the agent they had.
    "news_get_venturebeat.py": "SCRAPER_DEFAULT_USER_AGENT",  # 429 on each of its six feeds to the project's own agent, 200 to the browser's (2026-12-06, twice)
    "reddit_unified_etl.py": "SCRAPER_DEFAULT_USER_AGENT",  # its feeds come from a configuration: not compared, and Reddit answers nothing since T-260
    "news_get_uneed.py": "SCRAPER_DEFAULT_USER_AGENT",  # the name of a browser in the context of a browser of its own, which the site's challenge asks for
}


def named() -> dict[str, list[str]]:
    """The agent constants each module of the package imports from ``src.constants.etl``, by module (its path under ``news``)."""
    found: dict[str, list[str]] = {}
    for path in sorted(NEWS.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = [alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == "src.constants.etl" for alias in node.names if alias.name in AGENTS]
        if imported:
            found[path.relative_to(NEWS).as_posix()] = imported
    return found


def test_no_module_names_two_agents():
    """One module, one name."""
    assert sorted(name for name, imported in named().items() if len(imported) > 1) == []


def test_each_module_asks_under_the_agent_of_the_table():
    """A module that imports another agent than the table gives, or that names one and is missing from the table, fails by name."""
    found = {name: imported[0] for name, imported in named().items() if len(imported) == 1}

    assert {name: agent for name, agent in found.items() if ASKING_AS.get(name) != agent} == {}


def test_each_entry_of_the_table_names_a_module_that_asks_under_it():
    """A module that no longer exists, or that no longer imports its constant, is an entry to remove."""
    found = named()

    assert sorted(name for name, agent in ASKING_AS.items() if found.get(name) != [agent]) == []


def test_the_project_asks_as_a_machine_with_an_address_to_write_to():
    """Not a browser: the name, the version and the repository."""
    from src.constants.etl import WATCHTOWER_USER_AGENT

    assert WATCHTOWER_USER_AGENT == "Watchtower/1.0 (https://github.com/josmerod/watchtower)"
    assert "Mozilla" not in WATCHTOWER_USER_AGENT
