"""The helpers the news feeds share live once (T-392): a module of ``src/etl/news`` keeps no copy of them.

Reads the source of the modules: nothing is imported from them, and no test reaches the network.
"""

import ast
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
NEWS = CHECKOUT / "src" / "etl" / "news"
SHARED = "src.etl.news._feed"

# The eleven modules of T-374, which ask for their feeds with ``requests`` and read them through the helpers of the family.
FEED_READERS = [
    "news_get_arstechnica.py",
    "news_get_changelog.py",
    "news_get_genai_medium.py",
    "news_get_gooddevs.py",
    "news_get_google_ai_blog.py",
    "news_get_infoq.py",
    "news_get_kagi.py",
    "news_get_kdnuggets.py",
    "news_get_meneame.py",
    "news_get_thenewstack.py",
    "news_get_tldr.py",
]
HELPERS = {"_host", "_refusal", "_parse"}
CONSTANTS = {"HEADERS", "REQUEST_TIMEOUT", "TRANSIENT_ERRORS", "CHALLENGE_HEADER", "CHALLENGE_VALUE", "CHALLENGE_TITLE"}
# The scrapers of the family, which read an HTML page and not a feed: not the feed readers of T-392, they keep their rule.
TITLE_READERS = ["news_get_futuretools.py", "news_get_indiehackers.py", "news_get_medium.py", "news_get_uneed.py"]
# The two modules that carried the same date block; what a module calls when it parses a date itself.
DATED = ["news_get_techcrunch.py", "news_get_venturebeat.py"]
DATE_CALLS = {"strptime", "fromisoformat", "fromtimestamp"}


def _tree(name: str) -> ast.Module:
    return ast.parse((NEWS / name).read_text(encoding="utf-8"))


def _names_imported_from(tree: ast.Module, module: str) -> set[str]:
    return {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == module for alias in node.names}


def _names_defined_at_top_level(tree: ast.Module) -> set[str]:
    functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assigned = {target.id for node in tree.body if isinstance(node, ast.Assign) for target in node.targets if isinstance(target, ast.Name)}
    annotated = {node.target.id for node in tree.body if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
    return functions | assigned | annotated


@pytest.mark.parametrize("name", FEED_READERS)
def test_a_feed_reader_keeps_no_copy_of_the_shared_helpers(name: str) -> None:
    """Until T-392 each of the eleven carried its own ``_host``, ``_refusal`` and ``_parse`` and the constants of the request:
    copied module to module by T-374, so as not to mix a new module with the fixes. They live in ``_feed.py``, and each
    module imports them from there."""
    tree = _tree(name)

    assert not _names_defined_at_top_level(tree) & (HELPERS | CONSTANTS), sorted(_names_defined_at_top_level(tree) & (HELPERS | CONSTANTS))
    assert {"refusal", "parse"} <= _names_imported_from(tree, SHARED)


def test_no_feed_reader_reads_a_title_to_tell_a_challenge_page() -> None:
    """A challenge page is known by the status and the headers of the answer (T-392). The title that told one until now is in
    no feed reader any more, neither as code nor as a constant."""
    for path in sorted(NEWS.glob("*.py")):
        if path.name not in TITLE_READERS:
            assert "Just a moment" not in path.read_text(encoding="utf-8"), path.name


def test_the_scrapers_that_read_a_title_are_the_four_named() -> None:
    """A scraper of an HTML page is not a feed reader: there the content type says nothing, and the title of the interstitial is the
    sign it has. The list names the ones that keep the rule, and no other: when one drops it, its name comes off the list."""
    readers = {path.name for path in NEWS.glob("*.py") if "Just a moment" in path.read_text(encoding="utf-8")}

    assert readers == set(TITLE_READERS)


@pytest.mark.parametrize("name", DATED)
def test_techcrunch_and_venturebeat_read_a_date_through_the_one_function_of_the_family(name: str) -> None:
    """Both carried the same date block. Neither parses a date itself now: both call ``published_date``."""
    tree = _tree(name)

    called = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert not called & DATE_CALLS, sorted(called & DATE_CALLS)
    assert "published_date" in _names_imported_from(tree, SHARED)
