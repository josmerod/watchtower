"""Every raw ``source`` key a reader behind a tab that shows it has a name in ``SOURCE_NAMES``.

Four tabs show the ``source`` of an entry. The News tab shows it in its Fuente column. Shopping + Scavenging shows it on the
card of each entry («Fuente: …»). The Knowledge Garden shows it in its Fuente and Sitio columns, on its cards and in the list
of the saved items, where the records of the other tabs arrive too. The Tech Radar keeps it on the records its star saves.
Most readers write a key there (``arstechnica``, ``techcrunch_main``, ``audible_releases_etl``, ``lobsters``), and until
T-398 only the three feeds of Cloud Updates had a name: Top Tech and the Global search of the News tab showed every other key
as it comes. The key is data, which the search, the CSV export, the search service and the API read as it is, so it stays; the
tab shows the name, from ``src/web/dashboard/source_names.py``.

This guard reads the readers, and no key is copied here by hand. The syntax tree of each reader behind a source of a tab is
walked, and every write of a ``"source"`` key is resolved to the keys it can produce: a literal (``"arstechnica"``), the name
of the site (``SOURCE_NAME``), a loop variable over a dict of feeds (``for source, url in RSS_FEEDS.items()``), or an f-string
of both (``f"kagi_{category}"``). A stubbed fetch would show only the feeds the stub serves, so a feed added to a reader stayed
unseen; a run of the readers needs the network. The tree names every feed the code names, and a write of a shape this cannot
resolve fails the test with its line instead of passing over it.

The rules: a resolved key has a name in the map, or an entry in UNNAMED with its reason; a write whose value the code computes
(the domain off a link) is declared in COMPUTED with its reason, and a module that computes one undeclared fails; a key in the
map or in UNNAMED that no reader writes any more fails, so neither keeps a dead entry; where the key is itself a source of the
tab, its name is the one the tab gives it; and no name is an address.

The Feeds tab is read for one reader (``FEEDS_READERS``): the episodes of the podcasts, whose program is a key. The tab is not
in TABS, because none of these keys is a source of the tab: a Hacker News record names the site the story links to, and an
episode its program.
"""

import ast
import json
import re
from pathlib import Path

import pytest

from src.services.data_loader import FEEDS_SOURCES_CONFIG, KNOWLEDGE_SOURCES_CONFIG
from src.web.dashboard import source_names
from src.web.dashboard.components import knowledge_garden_tab as garden
from src.web.dashboard.components import news_tab as tab
from src.web.dashboard.components import scavenging_tab as shopping
from src.web.dashboard.components import tech_radar_tab as radar

CHECKOUT = Path(__file__).resolve().parents[2]
SRC = CHECKOUT / "src"
NEWS = SRC / "etl" / "news"

# Every registry names a module by its path under ``src``.
#
# The reader behind each source of the News tab, by registry key. Several share one: an ETL that reads several feeds writes
# one file per feed.
READERS = {
    "techcrunch": "etl/news/news_get_techcrunch.py",
    "venturebeat": "etl/news/news_get_venturebeat.py",
    "google_ai_blog": "etl/news/news_get_google_ai_blog.py",
    "arstechnica": "etl/news/news_get_arstechnica.py",
    "futuretools": "etl/news/news_get_futuretools.py",
    "bensbites": "etl/news/news_get_bensbites.py",
    "hackernews": "etl/news/news_get_ycombinator.py",
    "medium_genai": "etl/news/news_get_genai_medium.py",
    "medium_general": "etl/news/news_get_medium.py",
    "kdnuggets": "etl/news/news_get_kdnuggets.py",
    "meneame_general": "etl/news/news_get_meneame.py",
    "meneame_tecnologia": "etl/news/news_get_meneame.py",
    "indiehackers": "etl/news/news_get_indiehackers.py",
    "kagi_business": "etl/news/news_get_kagi.py",
    "kagi_science": "etl/news/news_get_kagi.py",
    "kagi_gaming": "etl/news/news_get_kagi.py",
    "kagi_ai": "etl/news/news_get_kagi.py",
    "kagi_europe": "etl/news/news_get_kagi.py",
    "kagi_spain": "etl/news/news_get_kagi.py",
    "microsiervos": "etl/news/microsiervos_etl.py",
    "spanish_tech": "etl/news/news_get_spanish_tech.py",
    "tldr": "etl/news/news_get_tldr.py",
    "newsapi": "etl/news/news_get_newsapi.py",
    "cloud_updates": "etl/news/news_get_cloud_updates.py",
    "valencia_local": "etl/news/news_get_valencia_local.py",
}

# The writer behind each source of the Knowledge Garden that writes a ``source``, by the key of its registry. The Reddit
# listings and HN Ask carry none (the garden names their source itself), and the sources whose records carry a name already
# (RSS Feeds, Substack, Trendshift, the listings of «Impresión 3D») are not read. Open Source Projects is written by the
# default of a field of its model, which its ETL never overrides.
GARDEN_READERS = {
    "gooddevs": "etl/news/news_get_gooddevs.py",
    "lobsters": "etl/news/news_get_lobsters.py",
    "devto": "etl/news/news_get_devto.py",
    "xteink_firmware": "etl/news/xteink_firmware_etl.py",
    "lesswrong": "etl/intelligence/lesswrong_etl.py",
    "opensource": "models/opensource_model.py",
}

# The reader behind each source of the Tech Radar that writes a ``source``, by the key of ``RADAR_SOURCES``. Three are
# readers of the News tab too, and the list of repositories of «Mi stack» carries a key of its own; the community pulse of
# Reddit carries none.
RADAR_READERS = {
    "google_ai": "etl/news/news_get_google_ai_blog.py",
    "verge_ai": "etl/news/news_get_verge_ai.py",
    "ollama": "etl/ai_platforms/ollama_library_etl.py",
    "kdnuggets": "etl/news/news_get_kdnuggets.py",
    "cloud_updates": "etl/news/news_get_cloud_updates.py",
    "azure_blog": "etl/news/news_get_azure_blog.py",
    "selfhosted": "etl/news/news_get_selfhosted.py",
    "unraid_forums": "etl/news/news_get_unraid_forums.py",
    "lemmy": "etl/news/news_get_lemmy.py",
    "infoq": "etl/news/news_get_infoq.py",
    "thenewstack": "etl/news/news_get_thenewstack.py",
    "phoronix": "etl/news/news_get_phoronix.py",
    "servethehome": "etl/news/news_get_sth.py",
    "changelog": "etl/news/news_get_changelog.py",
    "github_trending": "etl/github/github_trending_etl.py",
    "producthunt": "etl/news/news_get_producthunt_radar.py",
    "hn_frontpage": "etl/news/news_get_hn_frontpage.py",
    "lobsters": "etl/news/news_get_lobsters.py",
    "wired": "etl/news/news_get_wired.py",
    "mit_techreview": "etl/news/news_get_mit_techreview.py",
    "xataka": "etl/news/news_get_xataka.py",
    "mi_stack": "etl/github/stack_releases_etl.py",
}

# The writer behind each subtab of Shopping + Scavenging, by the key of ``SCAVENGING_SOURCES``: the ETL whose file the
# subtab reads. Gumroad is the exception: its ETL writes no ``source``, and the adapter of the tab is the only one that
# writes one. The aggregator of Audiobooks and Courses writes the key of each listing of its config, which the test reads
# next to it (``_listing_keys``).
SCAVENGING_READERS = {
    "audiobooks": "etl/goldigging/goldigging_scavenging_etl.py",
    "audiobooks_abtorrents": "etl/goldigging/abtorrents_etl.py",
    "courses": "etl/goldigging/goldigging_scavenging_etl.py",
    "audible": "etl/goldigging/audible_releases_etl.py",
    "gumroad_free": "web/dashboard/components/scavenging_tab.py",
    "viajeros_piratas": "etl/goldigging/viajeros_piratas_etl.py",
    "humble_books": "etl/goldigging/humble_books_etl.py",
    "epic_free": "etl/goldigging/epic_free_games_etl.py",
    "lifetimo": "etl/deals/lifetimo_etl.py",
    "product_hunt": "etl/news/news_get_producthunt_radar.py",
    "uneed": "etl/news/news_get_uneed.py",
}

# Each tab: its readers, and what the tab itself calls each of its sources.
TABS = {
    "news": (READERS, lambda: {key: config["name"] for key, config in tab._ALL_NEWS_SOURCES.items()}),
    "garden": (GARDEN_READERS, lambda: {key: config["name"] for key, config in KNOWLEDGE_SOURCES_CONFIG.items() if key in garden._subtab_source_keys()}),
    "radar": (RADAR_READERS, lambda: {source["key"]: source["label"].split(" ", 1)[-1] for source in radar.RADAR_SOURCES}),
    "shopping": (SCAVENGING_READERS, lambda: {source["key"]: source["label"] for source in shopping.SCAVENGING_SOURCES}),
}

# The Feeds tab shows what its records say of their origin (``feeds_tab._display_source``): a Hacker News story names the
# site it links to, which the reader computes off the link, and a podcast episode names its program, which is the key the
# reader gives each of its feeds (``PODCAST_FEEDS``). The program is shown through the map since T-411, so its reader is
# read here. The tab is not in TABS: none of these keys is a source of the tab, so neither test that ties a key to a
# registry of its tab reads anything here.
FEEDS_READERS = {
    "podcasts": "etl/news/news_get_podcasts.py",
}

# The readers under ``src/etl/news`` that write a ``source`` and feed a tab this guard does not read for: the events of
# Valencia (each venue its own). Listed so that a reader left out of every registry is seen here, instead of its keys
# staying unnamed unseen. An entry is a file by its path under ``src``, or a directory that ends with a slash: every
# module under it.
ELSEWHERE = {
    "etl/news/valencia_events_etl.py",
    "etl/news/valencia_events/",
}

AGGREGATOR = "etl/goldigging/goldigging_scavenging_etl.py"
SCAVENGING_CONFIG = SRC / "etl" / "goldigging" / "scavenging.json"

# Keys the column keeps as they are, and why.
UNNAMED = {
    "Ben's Bites": "the name of the site, which the reader already writes as a name",
    "Indie Hackers": "the name of the site, which the reader already writes as a name",
    "medium.com": "the domain of the site, which says what it is",
    "news.ycombinator.com": "the domain of the site, which says what it is",
    "BookFusion Ink": "the name of the firmware, which the reader already writes as a name",
    "Epic Games Store (vía Free To Keep)": "the store and the site the offer was read through, which the reader already writes as a name",
    "Product Hunt": "the name of the site, which the adapter of the tab already writes as a name",
    "Uneed": "the name of the site, which the adapter of the tab already writes as a name",
    "github_releases": "a release of the stack: the row names its repository, which the saved record keeps as its source",
    "unknown": "the reader's own word for a feed whose host it could not read",
}

# The readers that write a source their code computes, and what it is.
COMPUTED = {
    "etl/news/news_get_genai_medium.py": "the domain of the publication, read off the link of the entry",
    "etl/news/news_get_medium.py": "the domain of the publication, read off the link of the entry",
    "etl/news/news_get_ycombinator.py": "the domain of the page the story links to",
    "etl/news/news_get_newsapi.py": "the name of the article's outlet, which the answer of the API names for each entry",
    "etl/goldigging/goldigging_scavenging_etl.py": "the key of a listing of scavenging.json, which the test reads next to the module",
    "etl/news/news_get_gooddevs.py": "the host of the feed, read off its address",
    "etl/news/news_get_selfhosted.py": "the source of a feed of RSS_FEEDS, whose literals the test reads as well",
    "etl/news/xteink_firmware_etl.py": "the name of a firmware of RELEASE_FEEDS, a name already",
}

MODULES = sorted(path for path in NEWS.rglob("*.py") if "__pycache__" not in path.parts)
READ = sorted({module for readers, _names in TABS.values() for module in readers.values()} | set(FEEDS_READERS.values()))


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def _listing_keys() -> set[str]:
    """The keys the scavenging aggregator writes: each listing of its config that it reads, by its key there.

    ``process_category`` writes the key of the listing as the ``source`` of every entry it gives. The tree of the module
    cannot know them (its loop walks a dict the JSON holds), so the config is read next to it.
    """
    config = json.loads(SCAVENGING_CONFIG.read_text(encoding="utf-8"))
    return {name for sources in config.values() if isinstance(sources, dict) for name, info in sources.items() if isinstance(info, dict) and info.get("type") == "rss"}


def _is_key(node: ast.AST) -> bool:
    """Whether ``node`` is the string ``"source"``."""
    return isinstance(node, ast.Constant) and node.value == "source"


def _field_default(node: ast.AST) -> tuple[str | None, ast.expr | None]:
    """The name a class body assigns to directly, and the value it gives it (``source: str = "site"``); ``(None, None)`` for any other statement."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id, node.value
    if isinstance(node, ast.AnnAssign) and node.value is not None and isinstance(node.target, ast.Name):
        return node.target.id, node.value
    return None, None


def _writes(tree: ast.AST) -> list[tuple[int, ast.expr]]:
    """Every write of a ``"source"`` key in ``tree``, by line: its line and the value written.

    The ways a reader writes one: a ``"source": value`` entry of a dict, ``item["source"] = value``, a ``source=value``
    keyword (``dict(source=value)``, an ``update``, a model built field by field), ``setdefault("source", value)`` and the
    default of a field of a model (``source: str = "site"`` in a class body).
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            found += [(key.lineno, value) for key, value in zip(node.keys, node.values) if _is_key(key)]
        elif isinstance(node, ast.Assign):
            found += [(target.lineno, node.value) for target in node.targets if isinstance(target, ast.Subscript) and _is_key(target.slice)]
        elif isinstance(node, ast.Call):
            found += [(keyword.value.lineno, keyword.value) for keyword in node.keywords if keyword.arg == "source"]
        elif isinstance(node, ast.ClassDef):
            found += [(value.lineno, value) for statement in node.body for name, value in [_field_default(statement)] if name == "source"]
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "setdefault" and len(node.args) >= 2 and _is_key(node.args[0]):
            found.append((node.args[1].lineno, node.args[1]))
    return sorted(found, key=lambda write: write[0])


def _copied(value: ast.expr) -> tuple[bool, ast.expr | None]:
    """Whether ``value`` is the source of another entry read back (``item.get("source", default)``, ``item["source"]``), and the default if there is one."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "get" and value.args and _is_key(value.args[0]):
        return True, value.args[1] if len(value.args) >= 2 else None
    return (isinstance(value, ast.Subscript) and _is_key(value.slice)), None


def _assigned(node: ast.AST) -> tuple[str | None, object]:
    """The name ``node`` assigns a literal to, and the literal (``RSS_FEEDS = {...}``, ``SOURCE_NAME = "..."``); ``(None, None)`` for any other node."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        name, value = node.targets[0], node.value
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        name, value = node.target, node.value
    else:
        return None, None
    if not isinstance(name, ast.Name):
        return None, None
    try:
        return name.id, ast.literal_eval(value)
    except ValueError:
        return None, None


def _names(target: ast.expr) -> list[ast.Name]:
    """The names a ``for`` target binds, flattened: ``(position, (source, url))`` binds three."""
    if isinstance(target, ast.Name):
        return [target]
    return [name for item in getattr(target, "elts", []) for name in _names(item)]


class _Reader:
    """The keys a value written to a ``"source"`` key can be, read from the syntax tree of one module."""

    def __init__(self, tree: ast.AST):
        self.tree = tree
        # Each name the module assigns a literal: the dict of the feeds, the name of the site. Assigned two different ones,
        # it is nobody's guess.
        self.literals: dict[str, object] = {}
        self.changing: set[str] = set()
        for node in ast.walk(tree):
            name, value = _assigned(node)
            if name is None:
                continue
            if name in self.literals and self.literals[name] != value:
                self.changing.add(name)
            else:
                self.literals[name] = value

    def keys(self, value: ast.expr) -> tuple[set[str], bool]:
        """The keys ``value`` can be, and whether it can be something no literal names."""
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return {value.value}, False
        if isinstance(value, ast.Name):
            return self._name(value)
        if isinstance(value, ast.JoinedStr):
            keys: set[str] = {""}
            for part in value.values:
                part_keys, computed = self.keys(part.value) if isinstance(part, ast.FormattedValue) else self.keys(part)
                keys = {start + end for start in keys for end in part_keys}
                if computed or not part_keys:
                    return keys, True
            return keys, False
        if isinstance(value, ast.IfExp):
            body_keys, body_computed = self.keys(value.body)
            else_keys, else_computed = self.keys(value.orelse)
            return body_keys | else_keys, body_computed or else_computed
        return set(), True

    def _name(self, name: ast.Name) -> tuple[set[str], bool]:
        """What a name can be: what a loop around it yields, a literal of the module, or nothing this can name."""
        loop = self._loop(name)
        return self._yielded(loop, name) if loop is not None else self._literal(name.id)

    def _loop(self, name: ast.Name) -> ast.For | None:
        """The innermost ``for`` around ``name`` whose target binds it."""
        loops = [node for node in ast.walk(self.tree) if isinstance(node, ast.For) and node.lineno <= name.lineno <= node.end_lineno and any(target.id == name.id for target in _names(node.target))]
        return max(loops, key=lambda loop: loop.lineno) if loops else None

    def _yielded(self, loop: ast.For, name: ast.Name) -> tuple[set[str], bool]:
        """What ``loop`` yields where ``name`` stands: the keys of a dict iterated with ``items()``, or nothing this can name."""
        items, element = loop.iter, loop.target
        if isinstance(items, ast.Call) and isinstance(items.func, ast.Name) and items.func.id == "enumerate" and len(items.args) == 1 and isinstance(element, ast.Tuple) and len(element.elts) == 2:
            items, element = items.args[0], element.elts[1]
        if not (isinstance(items, ast.Call) and isinstance(items.func, ast.Attribute) and items.func.attr == "items" and isinstance(items.func.value, ast.Name)):
            return set(), True
        literal = self.literals.get(items.func.value.id)
        if not isinstance(literal, dict) or items.func.value.id in self.changing or not all(isinstance(key, str) for key in literal):
            return set(), True
        element = element.elts[0] if isinstance(element, ast.Tuple) else element
        return (set(literal), False) if isinstance(element, ast.Name) and element.id == name.id else (set(), True)

    def _literal(self, name: str) -> tuple[set[str], bool]:
        """The one literal the module assigns to ``name``, when it is a string."""
        value = self.literals.get(name)
        if isinstance(value, str) and name not in self.changing:
            return {value}, False
        return set(), True


def _sources(tree: ast.AST) -> tuple[set[str], list[int]]:
    """The keys the module writes into a ``"source"`` key, and the lines of the writes whose value its code computes.

    A value copied from another entry adds only its default, and only when that is a literal: what the entry carried was
    written by a write of its own, which is read here too.
    """
    reader = _Reader(tree)
    keys: set[str] = set()
    computed = []
    for line, value in _writes(tree):
        copied, default = _copied(value)
        if copied:
            if isinstance(default, ast.Constant) and isinstance(default.value, str) and default.value:
                keys.add(default.value)
            continue
        value_keys, value_computed = reader.keys(value)
        keys |= value_keys
        if value_computed:
            computed.append(line)
    return keys, computed


def _keys_by_module() -> dict[str, set[str]]:
    """The keys each module the guard reads writes; for the aggregator, with those of the listings of its config."""
    return {module: _sources(_tree(SRC / module))[0] | (_listing_keys() if module == AGGREGATOR else set()) for module in READ}


def _computed_by_module() -> dict[str, list[int]]:
    """The lines of the writes whose value the code computes, in every module read and every module declared in COMPUTED."""
    return {module: _sources(_tree(SRC / module))[1] for module in sorted(set(READ) | set(COMPUTED))}


def _read_as(module: str) -> str:
    """The tabs that read ``module`` and the key each knows it by."""
    read_by = [(name, readers) for name, (readers, _names) in TABS.items()] + [("feeds", FEEDS_READERS)]
    return "; ".join(f"{name} {key}" for name, readers in read_by for key, path in readers.items() if path == module) or "nowhere"


def _alike(one: str, other: str) -> bool:
    """Whether a written key and the key of a tab's registry are the same word (``producthunt`` and ``product_hunt``, ``dev.to`` and ``devto``)."""
    return re.sub(r"[^a-z0-9]", "", one) == re.sub(r"[^a-z0-9]", "", other)


def _declared(path: Path) -> bool:
    """Whether ``path`` is a module read for a tab, or one declared in ELSEWHERE: a file by its path, or any module under a directory of the list."""
    name = path.relative_to(SRC).as_posix()
    return name in READ or any(name == entry or (entry.endswith("/") and name.startswith(entry)) for entry in ELSEWHERE)


def test_the_readers_are_the_sources_of_the_news_tab_and_no_other():
    """READERS names each source of the News tab once, and nothing the tab does not read."""
    assert set(READERS) == set(tab._ALL_NEWS_SOURCES)


@pytest.mark.parametrize("tab_name", sorted(TABS))
def test_the_readers_are_sources_of_the_tab(tab_name):
    """A registry names sources of its tab. The News tab has one reader per source; the other tabs list only the readers that write a ``source``."""
    readers, names = TABS[tab_name]

    assert set(readers) <= set(names())


def test_every_module_of_news_that_writes_a_source_is_read_or_declared_elsewhere():
    """A reader left out of every registry is seen here: each module under ``src/etl/news`` that writes a ``source`` is read for a tab, or in ELSEWHERE.

    A new ETL has to choose: the registry of one of the four tabs, or ELSEWHERE.
    """
    unlisted = [path.relative_to(SRC).as_posix() for path in MODULES if not _declared(path) and _writes(_tree(path))]

    assert not unlisted, unlisted


def test_a_module_declared_elsewhere_still_writes_a_source():
    """One of ELSEWHERE that no longer writes a ``source`` goes off the list: the file itself, or every module under a directory."""
    gone = []
    for entry in sorted(ELSEWHERE):
        modules = [path for path in MODULES if path.relative_to(SRC).as_posix().startswith(entry)] if entry.endswith("/") else [SRC / entry]
        if not any(_writes(_tree(path)) for path in modules if path.is_file()):
            gone.append(entry)

    assert not gone, gone


@pytest.mark.parametrize("module", READ)
def test_the_reader_writes_a_source_key(module):
    """A reader of a registry that writes no ``source`` any more is not one: the row goes, or the write is found here."""
    assert _writes(_tree(SRC / module)), f"{module}: no write of a source key"


def test_the_config_read_for_the_aggregator_is_its_own():
    """The aggregator names its config file in its tree: the file read here is that one, and it lists a feed the aggregator reads."""
    named = {node.value for node in ast.walk(_tree(SRC / AGGREGATOR)) if isinstance(node, ast.Constant) and isinstance(node.value, str)}

    assert SCAVENGING_CONFIG.name in named
    assert _listing_keys()


def test_every_key_a_reader_writes_has_a_name_or_says_why_not():
    """Each key resolved from a reader is in SOURCE_NAMES or in UNNAMED, and neither keeps a key no reader writes."""
    keys_by_module = _keys_by_module()
    written = set().union(*keys_by_module.values())
    problems = []
    for module, keys in sorted(keys_by_module.items()):
        for raw in sorted(keys):
            if raw not in source_names.SOURCE_NAMES and raw not in UNNAMED:
                problems.append(f"{module} (read for {_read_as(module)}): writes the source {raw!r}, which has no name in SOURCE_NAMES and no entry in UNNAMED")
            if raw in source_names.SOURCE_NAMES and raw in UNNAMED:
                problems.append(f"{raw!r}: named in SOURCE_NAMES and listed in UNNAMED")
    problems += [f"SOURCE_NAMES names {raw!r}, which no reader writes" for raw in sorted(set(source_names.SOURCE_NAMES) - written)]
    problems += [f"UNNAMED lists {raw!r}, which no reader writes" for raw in sorted(set(UNNAMED) - written)]

    assert not problems, "\n".join(problems)


def test_the_writes_a_reader_computes_are_declared():
    """A write whose value the code computes is declared in COMPUTED with what it is; a declared module computes one."""
    problems = []
    for module, lines in _computed_by_module().items():
        if lines and module not in COMPUTED:
            problems.append(f"{module}:{lines}: writes a source its code computes, and is not in COMPUTED")
        elif module in COMPUTED and not lines:
            problems.append(f"{module}: is in COMPUTED and computes no source; take it off")

    assert not problems, "\n".join(problems)


def _ties(tab_name: str) -> dict[str, str]:
    """What a tab itself calls the keys its readers write: each written key that is a key of its registry, by the name the tab gives that source."""
    readers, names = TABS[tab_name]
    own = names()
    keys_by_module = _keys_by_module()
    return {raw: own[key] for key, module in readers.items() if key in own for raw in keys_by_module[module] if _alike(raw, key)}


@pytest.mark.parametrize("tab_name", sorted(TABS))
def test_a_key_that_is_a_source_of_the_tab_keeps_the_name_of_the_tab(tab_name):
    """``arstechnica`` and ``kagi_ai`` are keys of a registry too, and so are ``lobsters``, ``azure_blog`` and ``lifetimo``: the map says what the tab says."""
    registry = _ties(tab_name)

    assert registry, f"{tab_name}: no key of the map is a source of the tab; the rule reads nothing here"
    assert {raw: source_names.SOURCE_NAMES.get(raw) for raw in registry} == registry


def test_a_key_keeps_one_name_across_the_tabs():
    """One map for four tabs: a source that two of them list is called the same in both (``producthunt``, ``google_ai_blog``, ``lobsters``)."""
    listed_by: dict[str, dict[str, str]] = {}
    for tab_name in sorted(TABS):
        for raw, name in _ties(tab_name).items():
            listed_by.setdefault(raw, {})[tab_name] = name
    split = {raw: names for raw, names in listed_by.items() if len(set(names.values())) > 1}

    assert not split, split
    assert any(len(names) >= 2 for names in listed_by.values()), "no key is the source of two tabs; the rule reads nothing"


def test_no_name_is_an_address():
    """The repository is public and a person reads the column: a name is a name, not a key, not a host."""
    for raw, name in sorted(source_names.SOURCE_NAMES.items()):
        assert name and name == name.strip(), raw
        assert name != raw, raw
        assert not re.search(r"://|/|www\.|@", name), f"{raw}: {name}"
        assert not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", name), f"{raw}: {name} is a host name"


def test_a_key_with_no_name_passes_through():
    """A key the map does not know shows as it comes: never worse than before the map."""
    assert source_names.source_name("a_key_no_reader_wrote") == "a_key_no_reader_wrote"


def test_the_resolver_sees_each_way_a_reader_writes_a_key():
    """A literal, the name of the site, a loop over the feeds and an f-string of both give their keys; a value off the other
    element of the loop, or computed, is counted as computed; a value copied from another entry adds only its literal default;
    a keyword and the default of a field of a model give the literal they are given; a field of another name is no write."""
    snippet = """\
FEEDS = {"one": "first", "two": "second"}
SITE = "Site"
for feed, url in FEEDS.items():
    first = {"source": feed}
    second = dict(source=SITE)
    third = {"source": url}
for position, (feed, url) in enumerate(FEEDS.items()):
    fourth = {"source": f"site_{feed}"}
for category, url in FEEDS.items():
    fifth = {}
    fifth["source"] = feed if category else "elsewhere"
    sixth = {"source": fifth.get("source", "default")}
    seventh = {"source": fifth["source"]}
eighth = Record(source="keyword")


class Model:
    source: str = "field"
    other: str = "not a source"
"""

    assert _sources(ast.parse(snippet)) == ({"one", "two", "Site", "site_one", "site_two", "elsewhere", "default", "keyword", "field"}, [6, 11])
