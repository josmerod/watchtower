"""The JSON of the news ETLs is written whole, never onto the previous file (T-391).

``open(path, "w")`` empties a file before the first byte of its new text is there, so a dump that fails in the middle leaves half a
file where the previous one was, and the dashboard, the API and the freshness watcher read those files by exact path. Until T-391,
36 modules of ``src/etl/news`` wrote their JSON that way; three of them without naming an encoding. Now every one writes through
``write_json_whole``.

This guard reads the source. The syntax tree of every module under ``src/etl/news`` (and of the two JSON writes of the Humble Bundle
scraper) is walked, and a ``json.dump`` onto a file, or a ``json.dumps`` handed straight to ``write_text``, fails with its line,
unless it is in WHOLE_ALREADY: the one module that wrote whole before the helper existed, onto a temporary file of its own
that the same function swaps in. An exception whose function no longer dumps, or no longer swaps, fails too, so the list cannot rot.
The behaviour itself is run by ``Tests/etl/test_news_json_whole.py``.
"""

import ast
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
NEWS = CHECKOUT / "src" / "etl" / "news"
HUMBLEBUNDLES = CHECKOUT / "src" / "etl" / "games" / "games_get_humblebundles.py"

# The one that wrote whole before the helper existed, by the function that dumps onto its own temporary file. Four more carried a copy of their
# own, ``_write_json``, until T-392 (2): they call the helper where it stood, and stand in WRITTEN_WHOLE.
WHOLE_ALREADY = {
    "news_get_kagi.py": {"save_kagi_articles"},
}

# The modules that dumped onto the previous file until T-391. The 36 of the row, and microsiervos, whose latest file went the same
# way through ``write_text``; and the four that wrote whole through a copy of the helper until T-392 (2).
WRITTEN_WHOLE = [
    "microsiervos_etl.py",
    "news_get_arstechnica.py",
    "news_get_azure_blog.py",
    "news_get_bensbites.py",
    "news_get_changelog.py",
    "news_get_cloud_updates.py",
    "news_get_devto.py",
    "news_get_futuretools.py",
    "news_get_genai_medium.py",
    "news_get_gooddevs.py",
    "news_get_google_ai_blog.py",
    "news_get_hackernews_ask.py",
    "news_get_hn_frontpage.py",
    "news_get_indiehackers.py",
    "news_get_infoq.py",
    "news_get_kdnuggets.py",
    "news_get_lemmy.py",
    "news_get_lobsters.py",
    "news_get_medium.py",
    "news_get_meneame.py",
    "news_get_mit_techreview.py",
    "news_get_newsapi.py",
    "news_get_phoronix.py",
    "news_get_podcasts.py",
    "news_get_producthunt_radar.py",
    "news_get_selfhosted.py",
    "news_get_spanish_tech.py",
    "news_get_sth.py",
    "news_get_techcrunch.py",
    "news_get_thenewstack.py",
    "news_get_tldr.py",
    "news_get_uneed.py",
    "news_get_unraid_forums.py",
    "news_get_valencia_local.py",
    "news_get_verge_ai.py",
    "news_get_venturebeat.py",
    "news_get_wired.py",
    "news_get_xataka.py",
    "news_get_ycombinator.py",
    "reddit_unified_etl.py",
    "xteink_firmware_etl.py",
]

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_call(node: ast.AST, owner: str, name: str) -> bool:
    """Whether ``node`` is ``owner.name(...)``."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == owner
    )


def _enclosing(tree: ast.AST, node: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The innermost function of ``tree`` that holds ``node``; a module-level call has none."""
    holders = [function for function in ast.walk(tree) if isinstance(function, FUNCTIONS) and function.lineno <= node.lineno <= function.end_lineno]
    return max(holders, key=lambda function: function.lineno) if holders else None


DUMP = "json.dump onto a file the module opens itself"
DUMPS_TO_WRITE = "json.dumps handed to write_text, onto the previous file"


def _dumps(tree: ast.AST) -> list[tuple[int, str | None, str]]:
    """Every write of JSON text onto a file the module writes itself: its line, the function that holds it and how."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        how = ""
        if _is_call(node, "json", "dump"):
            how = DUMP
        elif isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "write", "writelines") and bool(node.args) and _is_call(node.args[0], "json", "dumps"):
            how = DUMPS_TO_WRITE
        if how:
            holder = _enclosing(tree, node)
            found.append((node.lineno, holder.name if holder else None, how))
    return found


def _swaps_in(tree: ast.AST) -> bool:
    """Whether a temporary file is swapped over another one in ``tree`` through ``replace_file(...)``: the one move of the family, which
    tries again while a reader holds the file (T-397). A module's own ``os.replace`` is not one: it fails the run at the first refusal."""
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "replace_file" for node in ast.walk(tree))


def _imports_write_json_whole(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.ImportFrom) and node.module == "src.utils.file_system" and any(alias.name == "write_json_whole" for alias in node.names) for node in ast.walk(tree)
    )


def _calls_write_json_whole(tree: ast.AST) -> int:
    return sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "write_json_whole" for node in ast.walk(tree))


MODULES = sorted(path for path in NEWS.rglob("*.py") if "__pycache__" not in path.parts)


@pytest.mark.parametrize("path", MODULES, ids=lambda path: path.relative_to(NEWS).as_posix())
def test_no_module_of_news_writes_json_onto_the_file_it_opens(path: Path):
    """A ``json.dump`` onto a file the module opens itself, or a ``json.dumps`` handed to ``write_text``, is a half file waiting to happen.

    The one that already wrote whole keeps its own copy (T-392 gathers it): there the dump goes to a temporary file, and the
    function that dumps is the one that swaps it in, through ``replace_file``.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    allowed = WHOLE_ALREADY.get(path.name, set())
    offenders = []
    for line, holder, how in _dumps(tree):
        if holder in allowed:
            (function,) = [function for function in ast.walk(tree) if isinstance(function, FUNCTIONS) and function.name == holder]
            if not _swaps_in(function):
                offenders.append(f"{path.name}:{line}: {holder} dumps in place and swaps nothing through replace_file (T-391, T-397)")
        else:
            offenders.append(f"{path.name}:{line}: {how}; write_json_whole(path, data) writes whole (T-391)")

    assert not offenders, "\n".join(offenders)


@pytest.mark.parametrize(("name", "functions"), sorted(WHOLE_ALREADY.items()))
def test_an_exception_still_dumps_and_swaps(name: str, functions: set[str]):
    """Each exception names exactly the functions that dump onto a temporary file, and each of them swaps it in.

    A function renamed, a copy moved to the helper, or a swap dropped: the entry goes with it, or the guard says so here.
    """
    tree = ast.parse((NEWS / name).read_text(encoding="utf-8"))
    assert {holder for _, holder, _ in _dumps(tree)} == functions
    for function in (node for node in ast.walk(tree) if isinstance(node, FUNCTIONS) and node.name in functions):
        assert _swaps_in(function), f"{name}: {function.name} dumps onto a temporary file and never swaps it in through replace_file"


@pytest.mark.parametrize("name", WRITTEN_WHOLE)
def test_the_module_writes_its_json_through_the_helper(name: str):
    """Each module that dumped onto the previous file imports ``write_json_whole`` and calls it.

    The first guard sees a dump; this sees that nothing replaced it with a write of another kind.
    """
    tree = ast.parse((NEWS / name).read_text(encoding="utf-8"))

    assert _imports_write_json_whole(tree), f"{name}: write_json_whole is not imported from src.utils.file_system"
    assert _calls_write_json_whole(tree) >= 1, f"{name}: write_json_whole is never called"


def test_the_list_names_every_module_that_dumps_or_writes_json():
    """No module of ``news`` is missing from the two lists: one that writes JSON through the helper, or with a dump of its own, is in one of them.

    A new ETL that writes JSON has to choose: the helper, or a justified place in WHOLE_ALREADY.
    """
    listed = set(WHOLE_ALREADY) | set(WRITTEN_WHOLE)
    unlisted = []
    for path in MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.name not in listed and (_calls_write_json_whole(tree) or _dumps(tree)):
            unlisted.append(path.name)

    assert not unlisted, unlisted


def test_the_two_json_writes_of_the_humble_bundle_scraper_are_whole():
    """``games_get_humblebundles.py`` wrote its bundles, and the debug dump of what the page held, onto the previous file (T-391).

    The rest of that module is not this guard's: only that no JSON is dumped in place, and that both writes went to the helper.
    """
    tree = ast.parse(HUMBLEBUNDLES.read_text(encoding="utf-8"))

    assert _dumps(tree) == []
    assert _imports_write_json_whole(tree)
    assert _calls_write_json_whole(tree) == 2


if __name__ == "__main__":
    pytest.main([__file__])
