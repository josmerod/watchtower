"""Every raw ``source`` key a reader behind the News tab writes has a name in ``SOURCE_NAMES``.

The News tab shows the ``source`` of an entry in its Fuente column. Most readers under ``src/etl/news`` write a key there
(``arstechnica``, ``techcrunch_main``, ``kagi_ai``), and until T-398 only the three feeds of Cloud Updates had a name: Top Tech
and the Global search of the tab showed every other key as it comes. The key is data, which the search, the CSV export, the
search service and the API read as it is, so it stays; the column shows the name, from ``src/web/dashboard/source_names.py``.

This guard reads the readers, and no key is copied here by hand. The syntax tree of each reader behind a source of the tab is
walked, and every write of a ``"source"`` key is resolved to the keys it can produce: a literal (``"arstechnica"``), the name
of the site (``SOURCE_NAME``), a loop variable over a dict of feeds (``for source, url in RSS_FEEDS.items()``), or an f-string
of both (``f"kagi_{category}"``). A stubbed fetch would show only the feeds the stub serves, so a feed added to a reader stayed
unseen; a run of the readers needs the network. The tree names every feed the code names, and a write of a shape this cannot
resolve fails the test with its line instead of passing over it.

The rules: a resolved key has a name in the map, or an entry in UNNAMED with its reason; a write whose value the code computes
(the domain off a link) is declared in COMPUTED with its reason, and a module that computes one undeclared fails; a key in the
map or in UNNAMED that no reader writes any more fails, so neither keeps a dead entry; where the key is itself a source of the
tab, its name is the registry's; and no name is an address.
"""

import ast
import re
from pathlib import Path

import pytest

from src.web.dashboard import source_names
from src.web.dashboard.components import news_tab as tab

CHECKOUT = Path(__file__).resolve().parents[2]
NEWS = CHECKOUT / "src" / "etl" / "news"

# The reader behind each source of the News tab, by registry key. Several share one: an ETL that reads several feeds writes
# one file per feed.
READERS = {
    "techcrunch": "news_get_techcrunch.py",
    "venturebeat": "news_get_venturebeat.py",
    "google_ai_blog": "news_get_google_ai_blog.py",
    "arstechnica": "news_get_arstechnica.py",
    "futuretools": "news_get_futuretools.py",
    "bensbites": "news_get_bensbites.py",
    "hackernews": "news_get_ycombinator.py",
    "medium_genai": "news_get_genai_medium.py",
    "medium_general": "news_get_medium.py",
    "kdnuggets": "news_get_kdnuggets.py",
    "meneame_general": "news_get_meneame.py",
    "meneame_tecnologia": "news_get_meneame.py",
    "indiehackers": "news_get_indiehackers.py",
    "kagi_business": "news_get_kagi.py",
    "kagi_science": "news_get_kagi.py",
    "kagi_gaming": "news_get_kagi.py",
    "kagi_ai": "news_get_kagi.py",
    "kagi_europe": "news_get_kagi.py",
    "kagi_spain": "news_get_kagi.py",
    "microsiervos": "microsiervos_etl.py",
    "spanish_tech": "news_get_spanish_tech.py",
    "tldr": "news_get_tldr.py",
    "cloud_updates": "news_get_cloud_updates.py",
    "valencia_local": "news_get_valencia_local.py",
}

# The modules under ``src/etl/news`` that write a ``source`` and feed another tab: the Tech Radar, the Knowledge Garden, the
# Feeds tab, the events of Valencia. Listed so that a reader left out of READERS is seen here, instead of its keys staying
# unnamed unseen.
ELSEWHERE = {
    "news_get_azure_blog.py",
    "news_get_changelog.py",
    "news_get_devto.py",
    "news_get_gooddevs.py",
    "news_get_hn_frontpage.py",
    "news_get_infoq.py",
    "news_get_lemmy.py",
    "news_get_lobsters.py",
    "news_get_mit_techreview.py",
    "news_get_phoronix.py",
    "news_get_podcasts.py",
    "news_get_producthunt_radar.py",
    "news_get_selfhosted.py",
    "news_get_sth.py",
    "news_get_thenewstack.py",
    "news_get_uneed.py",
    "news_get_unraid_forums.py",
    "news_get_verge_ai.py",
    "news_get_wired.py",
    "news_get_xataka.py",
    "valencia_events/normalise.py",
    "valencia_events/records.py",
    "valencia_events/sources/eventbrite.py",
    "valencia_events/sources/meetup.py",
    "valencia_events/sources/visitvalencia.py",
    "valencia_events_etl.py",
    "xteink_firmware_etl.py",
}

# Keys the column keeps as they are, and why.
UNNAMED = {
    "Ben's Bites": "the name of the site, which the reader already writes as a name",
    "Indie Hackers": "the name of the site, which the reader already writes as a name",
    "medium.com": "the domain of the site, which says what it is",
    "news.ycombinator.com": "the domain of the site, which says what it is",
}

# The readers that write a source their code computes, and what it is.
COMPUTED = {
    "news_get_genai_medium.py": "the domain of the publication, read off the link of the entry",
    "news_get_medium.py": "the domain of the publication, read off the link of the entry",
    "news_get_ycombinator.py": "the domain of the page the story links to",
}

MODULES = sorted(path for path in NEWS.rglob("*.py") if "__pycache__" not in path.parts)
BEHIND_THE_TAB = sorted(set(READERS.values()))


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def _is_key(node: ast.AST) -> bool:
    """Whether ``node`` is the string ``"source"``."""
    return isinstance(node, ast.Constant) and node.value == "source"


def _takes_a_keyword(call: ast.Call) -> bool:
    """Whether ``call`` is ``dict(...)`` or an ``update(...)``: both take a ``source=`` keyword."""
    return (isinstance(call.func, ast.Name) and call.func.id == "dict") or (isinstance(call.func, ast.Attribute) and call.func.attr == "update")


def _writes(tree: ast.AST) -> list[tuple[int, ast.expr]]:
    """Every write of a ``"source"`` key in ``tree``, by line: its line and the value written.

    The ways a reader writes one: a ``"source": value`` entry of a dict, ``item["source"] = value``, ``dict(source=value)`` and
    its ``update``, and ``setdefault("source", value)``.
    """
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            found += [(key.lineno, value) for key, value in zip(node.keys, node.values) if _is_key(key)]
        elif isinstance(node, ast.Assign):
            found += [(target.lineno, node.value) for target in node.targets if isinstance(target, ast.Subscript) and _is_key(target.slice)]
        elif isinstance(node, ast.Call) and _takes_a_keyword(node):
            found += [(keyword.value.lineno, keyword.value) for keyword in node.keywords if keyword.arg == "source"]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "setdefault" and len(node.args) >= 2 and _is_key(node.args[0]):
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
    return {name: _sources(_tree(NEWS / name))[0] for name in BEHIND_THE_TAB}


def test_the_readers_are_the_sources_of_the_news_tab_and_no_other():
    """READERS names each source of the tab once, and nothing the tab does not read."""
    assert set(READERS) == set(tab._ALL_NEWS_SOURCES)


def test_every_module_of_news_that_writes_a_source_is_read_or_declared_elsewhere():
    """A reader left out of READERS is seen here: every module under ``src/etl/news`` that writes a ``source`` is read for the tab, or in ELSEWHERE.

    A new ETL has to choose: a source of the News tab (READERS), or of another tab (ELSEWHERE).
    """
    listed = set(BEHIND_THE_TAB) | ELSEWHERE
    unlisted = [path.relative_to(NEWS).as_posix() for path in MODULES if path.relative_to(NEWS).as_posix() not in listed and _writes(_tree(path))]

    assert not unlisted, unlisted


def test_a_module_declared_elsewhere_still_writes_a_source():
    """One of ELSEWHERE that no longer writes a ``source`` goes off the list."""
    gone = [name for name in sorted(ELSEWHERE) if not _writes(_tree(NEWS / name))]

    assert not gone, gone


@pytest.mark.parametrize("name", BEHIND_THE_TAB)
def test_the_reader_writes_a_source_key(name):
    """A reader of the table that writes no ``source`` any more is not one: the row goes, or the write is found here."""
    assert _writes(_tree(NEWS / name)), f"{name}: no write of a source key"


def test_every_key_a_reader_writes_has_a_name_or_says_why_not():
    """Each key resolved from a reader is in SOURCE_NAMES or in UNNAMED, and neither keeps a key no reader writes."""
    keys_by_module = _keys_by_module()
    written = set().union(*keys_by_module.values())
    problems = []
    for name in BEHIND_THE_TAB:
        read_as = ", ".join(sorted(key for key, reader in READERS.items() if reader == name))
        for raw in sorted(keys_by_module[name]):
            if raw not in source_names.SOURCE_NAMES and raw not in UNNAMED:
                problems.append(f"{name} (read as {read_as}): writes the source {raw!r}, which has no name in SOURCE_NAMES and no entry in UNNAMED")
            if raw in source_names.SOURCE_NAMES and raw in UNNAMED:
                problems.append(f"{raw!r}: named in SOURCE_NAMES and listed in UNNAMED")
    problems += [f"SOURCE_NAMES names {raw!r}, which no reader behind the tab writes" for raw in sorted(set(source_names.SOURCE_NAMES) - written)]
    problems += [f"UNNAMED lists {raw!r}, which no reader behind the tab writes" for raw in sorted(set(UNNAMED) - written)]

    assert not problems, "\n".join(problems)


def test_the_writes_a_reader_computes_are_declared():
    """A write whose value the code computes is declared in COMPUTED with what it is; a declared module computes one."""
    problems = []
    for name in sorted(set(BEHIND_THE_TAB) | set(COMPUTED)):
        lines = _sources(_tree(NEWS / name))[1]
        if lines and name not in COMPUTED:
            problems.append(f"{name}:{lines}: writes a source its code computes, and is not in COMPUTED")
        elif name in COMPUTED and not lines:
            problems.append(f"{name}: is in COMPUTED and computes no source; take it off")

    assert not problems, "\n".join(problems)


def test_a_key_that_is_a_source_of_the_tab_keeps_the_name_of_the_registry():
    """``arstechnica`` and ``kagi_ai`` are keys of the registries too: the map says what the registry says."""
    registry = {raw: tab._ALL_NEWS_SOURCES[raw]["name"] for keys in _keys_by_module().values() for raw in keys & set(tab._ALL_NEWS_SOURCES)}

    assert {raw: source_names.SOURCE_NAMES.get(raw) for raw in registry} == registry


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
    element of the loop, or computed, is counted as computed; a value copied from another entry adds only its literal default."""
    snippet = """\
FEEDS = {"one": "https://example.test/one", "two": "https://example.test/two"}
SITE = "Site"
for source, url in FEEDS.items():
    first = {"source": source}
    second = dict(source=SITE)
    third = {"source": url}
for position, (source, url) in enumerate(FEEDS.items()):
    fourth = {"source": f"site_{source}"}
for category, url in FEEDS.items():
    fifth = {}
    fifth["source"] = source if category else "elsewhere"
    sixth = {"source": fifth.get("source", "default")}
    seventh = {"source": fifth["source"]}
"""

    assert _sources(ast.parse(snippet)) == ({"one", "two", "Site", "site_one", "site_two", "elsewhere", "default"}, [6, 11])
