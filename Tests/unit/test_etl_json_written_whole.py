"""The JSON of the ETLs outside ``news`` is written whole, never onto the previous file.

``open(path, "w")`` empties a file before the first byte of its new text is there, so a dump that fails in the middle (data that
cannot be encoded, a disk full, a power cut) leaves half a file where the previous one was. The dashboard, the API and the
freshness watcher read those files by exact path. ``news`` went through ``write_json_whole`` in T-391 and the base class in the
change before this one; the rest of ``src/etl`` was never done: 43 modules dumped onto their own path, and one handed its
DataFrame to pandas' ``to_json`` with the path. Now every one writes through the helper.

This guard reads the source, as ``Tests/unit/test_news_json_written_whole.py`` does for ``news``. The syntax tree of every module
under ``src/etl`` outside ``news`` is walked, and three kinds of write fail with their line: a ``json.dump`` onto a file, a
``json.dumps`` (or pydantic's ``model_dump_json``) handed to ``write_text`` or ``write``, alone or inside what else is written,
and a ``to_json`` onto a path. The last test feeds each kind to the guard as code. The behaviour itself is run by the tests of
the packages, under ``Tests/etl/test_etl_json_whole_<package>.py``.

Three lists name what is not a failure:

- ``WHOLE_ALREADY``: the modules that wrote whole before the helper existed, by the function that writes onto a temporary file
  of its own and swaps it in. They stay as they are. An exception whose function no longer writes, no longer writes onto a
  temporary file, or no longer swaps it in, fails too: the list cannot rot.
- ``WRITTEN_WHOLE``: the modules that write their JSON through ``write_json_whole``. Each imports it and calls it. A new ETL
  that writes JSON has to choose: the helper, or a justified place in one of the other two lists.
- ``WRITTEN_IN_PLACE``: the writes that stay in place on purpose, with the reason.

Not this guard's, each with its own or with none yet: ``news`` (``Tests/unit/test_news_json_written_whole.py``), ``base.py``
(``Tests/unit/test_base_json_written_whole.py``), ``games_get_fanatical.py`` (another agent's; it writes no JSON of its own) and
``expanded/newsapi_etl.py`` (it waits for a decision of the user).
"""

import ast
import re
from pathlib import Path
from typing import NamedTuple

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
ETL = CHECKOUT / "src" / "etl"

# Not walked: news has its own guard, and these three are another agent's or wait for the user.
NOT_WALKED = {"base.py", "games/games_get_fanatical.py", "expanded/newsapi_etl.py"}

# The modules that wrote whole before the helper existed, by the function that writes onto a temporary file of its own.
WHOLE_ALREADY = {
    "games/exchange_rates.py": {"save_rate"},
    "games/games_get_deals.py": {"_save"},
    "games/games_tracker_common.py": {"save_frame"},
    "goldigging/abtorrents_etl.py": {"_save"},
    "goldigging/epic_free_games_etl.py": {"_save"},
    "goldigging/goldigging_coursera_courses.py": {"save_courses"},
    "goldigging/goldigging_deeplearningai_courses.py": {"save_courses"},
    "goldigging/goldigging_youtube_posts.py": {"write_theme_files", "process_topic"},
    "price_watch/common.py": {"write_json"},
}

# The writes that stay onto the previous file on purpose, by the function that writes.
WRITTEN_IN_PLACE = {
    "circuit_breaker.py": {
        "_save_state": "pydantic's text (model_dump_json): the helper cannot write it byte for byte, as the checkpoint of the base class",
    },
    "price_watch/history.py": {
        "append_reading": "a log of one JSON record a line, appended, not one document; its reader skips a damaged line by design",
    },
}

# The modules that write their JSON through the helper: the eight that carried a ``_write_json`` (T-392), the shared run summary and the Humble
# Bundle scraper (T-391, T-392), then the 44 of this change.
WRITTEN_WHOLE = [
    "benchmarks/bridgebench_etl.py",
    "benchmarks/livebench_etl.py",
    "benchmarks/model_leaderboard_etl.py",
    "benchmarks/openrouter_models_etl.py",
    "cinema/cinema_sessions_etl.py",
    "github/trendshift_etl.py",
    "skills_mcp/common.py",
    "stl/common.py",
    "games/games_get_humblebundles.py",
    "run_summary.py",
    "adhd/adhd_publications_etl.py",
    "ai_platforms/ollama_library_etl.py",
    "ai_platforms/replicate_explore_playwright_etl.py",
    "ai_platforms/replicate_models_etl.py",
    "analytics/trends_etl.py",
    "analytics/weekly_digest_etl.py",
    "arxiv/alphaxiv_trending_etl.py",
    "arxiv/arxiv_etl.py",
    "arxiv/hf_daily_papers_etl.py",
    "courses/aws_skill_builder_etl.py",
    "courses/gcp_skills_boost_etl.py",
    "courses/linkedin_learning_etl.py",
    "courses/ms_applied_skills_etl.py",
    "courses/udemy_spreadsheet_etl.py",
    "deals/lifetimo_etl.py",
    "expanded/github_analytics_etl.py",
    "expanded/hashnode_etl.py",
    "expanded/kaggle_etl.py",
    "expanded/openalex_etl.py",
    "expanded/package_registry_etl.py",
    "expanded/stackexchange_etl.py",
    "fourchan/fourchan_generals_etl.py",
    "games/games_get_itchio_trending.py",
    "github/github_trending_etl.py",
    "github/stack_eol_etl.py",
    "github/stack_releases_etl.py",
    "goldigging/audible_releases_etl.py",
    "goldigging/goldigging_coursera_courses.py",
    "goldigging/goldigging_deeplearningai_courses.py",
    "goldigging/goldigging_pluralsight_courses.py",
    "goldigging/goldigging_scavenging_etl.py",
    "goldigging/gumroad_scraper_etl.py",
    "goldigging/humble_books_etl.py",
    "goldigging/viajeros_piratas_etl.py",
    "intelligence/lesswrong_etl.py",
    "intelligence/nvd_cve_etl.py",
    "markets/coingecko_etl.py",
    "neurodivergent/adhd_friendly_locations_etl.py",
    "rss_feeds/rss_feed_etl.py",
    "security/osv_stack_advisories_etl.py",
    "security/security_feeds_etl.py",
    "spanish_public_aid/_portal_base.py",
    "substack/substack_etl.py",
    "youtube_shorts_ocr_etl.py",
    # the GG.deals ETL (T-405), written whole from its first commit
    "games/games_get_ggdeals_bundles.py",
]

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
TEMPORARY = re.compile(r"tmp|partial|temp", re.IGNORECASE)
DUMP = "json.dump onto a file the module opens itself"
DUMPS_TO_TEXT = "JSON text handed to {}, onto the previous file"
TO_JSON = "a DataFrame handed to to_json with the path"
HOW = "write_json_whole(path, data) writes whole"


class Write(NamedTuple):
    """A write of JSON onto a file: its line, the function that holds it, how, and the expression that names the file."""

    line: int
    holder: str | None
    how: str
    path: str | None


def _is_call(node: ast.AST, owner: str, name: str) -> bool:
    """Whether ``node`` is ``owner.name(...)``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name and isinstance(node.func.value, ast.Name) and node.func.value.id == owner


def _enclosing(tree: ast.AST, node: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The innermost function of ``tree`` that holds ``node``; a module-level call has none."""
    holders = [function for function in ast.walk(tree) if isinstance(function, FUNCTIONS) and function.lineno <= node.lineno <= function.end_lineno]
    return max(holders, key=lambda function: function.lineno) if holders else None


def _function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    return next((node for node in ast.walk(tree) if isinstance(node, FUNCTIONS) and node.name == name), None)


def _holds_json_text(node: ast.AST) -> bool:
    """Whether ``node`` is a call that makes JSON text: ``json.dumps(...)`` or pydantic's ``model_dump_json(...)``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (node.func.attr == "model_dump_json" or _is_call(node, "json", "dumps"))


def _is_json_text(node: ast.AST) -> bool:
    """``_holds_json_text``, or a sum or an f-string around such a call."""
    if _holds_json_text(node):
        return True
    if isinstance(node, ast.BinOp):
        return _is_json_text(node.left) or _is_json_text(node.right)
    if isinstance(node, ast.JoinedStr):
        return any(_is_json_text(value.value) for value in node.values if isinstance(value, ast.FormattedValue))
    return False


def _opened_with(tree: ast.AST, handle: str, node: ast.AST) -> ast.AST | None:
    """The path of the ``open(...)`` of the ``with`` that binds ``handle`` around ``node``; None when there is none."""
    for statement in ast.walk(tree):
        if not isinstance(statement, (ast.With, ast.AsyncWith)) or not (statement.lineno <= node.lineno <= statement.end_lineno):
            continue
        for item in statement.items:
            bound = [item.optional_vars.id] if isinstance(item.optional_vars, ast.Name) else [element.id for element in item.optional_vars.elts if isinstance(element, ast.Name)] if isinstance(item.optional_vars, ast.Tuple) else []
            opened = item.context_expr
            if handle in bound and isinstance(opened, ast.Call) and opened.args:
                return opened.args[0]
    return None


def _writes(tree: ast.AST) -> list[Write]:
    """Every write of JSON onto a file, in the order of the source: a dump onto an open file, JSON text handed to ``write_text`` or
    ``write``, or a DataFrame sent to ``to_json`` with the path. A ``json.dumps`` that goes elsewhere is not a write."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        holder = _enclosing(tree, node)
        name = holder.name if holder else None
        if _is_call(node, "json", "dump"):
            handle = node.args[1].id if len(node.args) > 1 and isinstance(node.args[1], ast.Name) else next((keyword.value.id for keyword in node.keywords if keyword.arg == "fp" and isinstance(keyword.value, ast.Name)), None)
            found.append(Write(node.lineno, name, DUMP, ast.unparse(_opened_with(tree, handle, node)) if handle and _opened_with(tree, handle, node) else None))
        elif isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "write", "writelines") and node.args and _is_json_text(node.args[0]):
            path = node.func.value
            if node.func.attr != "write_text" and isinstance(path, ast.Name) and _opened_with(tree, path.id, node) is not None:
                path = _opened_with(tree, path.id, node)
            found.append(Write(node.lineno, name, DUMPS_TO_TEXT.format(node.func.attr + "()"), ast.unparse(path)))
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "to_json" and node.args and not isinstance(node.args[0], ast.Constant):
            found.append(Write(node.lineno, name, TO_JSON, ast.unparse(node.args[0])))
    return sorted(found)


def _swaps_in(tree: ast.AST) -> bool:
    """Whether ``tree`` swaps a file over another one: through ``replace_file``, which tries again while a reader holds it (T-357), or ``os.replace``."""
    return any(isinstance(node, ast.Call) and ((isinstance(node.func, ast.Name) and node.func.id == "replace_file") or _is_call(node, "os", "replace") or _is_call(node, "os", "rename")) for node in ast.walk(tree))


def _imports_write_json_whole(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.ImportFrom) and node.module == "src.utils.file_system" and any(alias.name == "write_json_whole" for alias in node.names) for node in ast.walk(tree))


def _calls_write_json_whole(tree: ast.AST) -> int:
    return sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "write_json_whole" for node in ast.walk(tree))


def _offenders(relative: str, tree: ast.AST, allowed: dict[str, set[str]] | None = None, kept: dict[str, set[str]] | None = None) -> list[str]:
    """What the guard says about ``relative``: a line for every write of JSON onto the previous file."""
    allowed = WHOLE_ALREADY if allowed is None else allowed
    kept = WRITTEN_IN_PLACE if kept is None else kept
    said = []
    for write in _writes(tree):
        function = _function(tree, write.holder) if write.holder else None
        if write.holder in allowed.get(relative, set()):
            if write.path is None or not TEMPORARY.search(write.path) or function is None or not _swaps_in(function):
                said.append(f"{relative}:{write.line}: {write.holder} is in WHOLE_ALREADY and writes onto {write.path or 'a file'} in place, or swaps nothing in")
        elif write.holder not in kept.get(relative, set()):
            said.append(f"{relative}:{write.line}: {write.holder}: {write.how}; {HOW}")
    return said


def _walked() -> list[Path]:
    """Every module under ``src/etl`` but ``news``, the base class and the two that are another agent's or wait for the user."""
    return sorted(path for path in ETL.rglob("*.py") if "__pycache__" not in path.parts and "news" not in path.relative_to(ETL).parts[:-1] and path.relative_to(ETL).as_posix() not in NOT_WALKED)


def _relative(path: Path) -> str:
    return path.relative_to(ETL).as_posix()


MODULES = _walked()


@pytest.mark.parametrize("path", MODULES, ids=_relative)
def test_no_json_of_the_etls_is_written_onto_the_previous_file(path: Path):
    """A ``json.dump`` onto a file the module opens, JSON text handed to ``write_text`` or ``write``, or a ``to_json`` with the
    path: a half file waiting to happen. The functions in WHOLE_ALREADY write onto a temporary file and swap it in."""
    tree = ast.parse(path.read_text(encoding="utf-8"))

    assert not _offenders(_relative(path), tree), "\n".join(_offenders(_relative(path), tree))


@pytest.mark.parametrize("name", sorted(WHOLE_ALREADY))
def test_an_exception_writes_a_temporary_file_and_swaps_it_in(name: str):
    """Each entry names exactly the functions that write JSON in that module, and each writes onto a temporary file that it swaps in.

    A function renamed, a write moved to the helper, a swap dropped, or one that writes onto the previous file again: the entry
    goes with it, or the guard says so here.
    """
    tree = ast.parse((ETL / name).read_text(encoding="utf-8"))

    assert {write.holder for write in _writes(tree)} == WHOLE_ALREADY[name], f"{name}: the functions that write JSON moved; WHOLE_ALREADY names {sorted(WHOLE_ALREADY[name])}"
    assert not _offenders(name, tree), "\n".join(_offenders(name, tree))


@pytest.mark.parametrize("name", sorted(WRITTEN_IN_PLACE))
def test_what_stays_in_place_is_still_there_and_is_all_that_stays(name: str):
    """Each entry names exactly the functions that write JSON onto the previous file in that module: one more is a failure of the
    first test, one less is an entry to remove."""
    tree = ast.parse((ETL / name).read_text(encoding="utf-8"))

    assert {write.holder for write in _writes(tree)} == set(WRITTEN_IN_PLACE[name]), f"{name}: the writes in place moved; WRITTEN_IN_PLACE names {sorted(WRITTEN_IN_PLACE[name])}"


@pytest.mark.parametrize("name", WRITTEN_WHOLE)
def test_the_module_writes_its_json_through_the_helper(name: str):
    """Each module of the list imports ``write_json_whole`` and calls it.

    The first guard sees a dump; this sees that nothing replaced it with a write of another kind.
    """
    tree = ast.parse((ETL / name).read_text(encoding="utf-8"))

    assert _imports_write_json_whole(tree), f"{name}: write_json_whole is not imported from src.utils.file_system"
    assert _calls_write_json_whole(tree) >= 1, f"{name}: write_json_whole is never called"


def test_the_lists_name_every_module_that_writes_json():
    """No module walked is missing from the lists: one that writes JSON through the helper, or with a write of its own, is in one of them.

    A new ETL that writes JSON has to choose: the helper and a line in WRITTEN_WHOLE, or a justified place in another list.
    """
    named = set(WHOLE_ALREADY) | set(WRITTEN_IN_PLACE) | set(WRITTEN_WHOLE)
    unlisted = []
    for path in MODULES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _relative(path) not in named and (_calls_write_json_whole(tree) or _writes(tree)):
            unlisted.append(_relative(path))
    missing = [name for name in sorted(named) if not (ETL / name).is_file()]

    assert not unlisted, unlisted
    assert not missing, f"named in a list and not under src/etl: {missing}"


SAMPLE = '''
import json
import os


def onto_the_file(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)


def onto_the_file_too(path, data):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    with open(path, "w") as handle:
        handle.write(json.dumps(data) + "\\n")
    state.write_text(self.state.model_dump_json(indent=2), encoding="utf-8")


def a_frame_onto_the_path(path, frame):
    frame.to_json(path, orient="records")
    text = frame.to_json(orient="records")


def whole_by_itself(path, data):
    with open(f"{path}.partial", "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    os.replace(f"{path}.partial", path)


def whole_by_the_helper(path, data):
    write_json_whole(path, data)


def not_a_write(data):
    return json.dumps(data)
'''


def test_the_guard_sees_the_three_kinds_of_write_and_nothing_else():
    """A dump onto an open file, JSON text handed to ``write_text`` and to ``write``, pydantic's text, a frame sent to ``to_json``
    with the path: code. A ``json.dumps`` that goes elsewhere, a ``to_json`` that returns its text, a temporary file that is
    swapped in, and the helper: not a failure."""
    tree = ast.parse(SAMPLE)
    writes = _writes(tree)

    assert [(write.line, write.holder, write.path) for write in writes] == [
        (_line("json.dump(data, handle, indent=2)"), "onto_the_file", "path"),
        (_line("path.write_text("), "onto_the_file_too", "path"),
        (_line("handle.write("), "onto_the_file_too", "path"),
        (_line("state.write_text("), "onto_the_file_too", "state"),
        (_line("frame.to_json(path"), "a_frame_onto_the_path", "path"),
        (_line('with open(f"{path}.partial"') + 1, "whole_by_itself", "f'{path}.partial'"),
    ]
    allowed = {"sample.py": {"whole_by_itself"}}
    said = _offenders("sample.py", tree, allowed=allowed)
    assert [item.split(": ")[0] for item in said] == ["sample.py:8", "sample.py:12", "sample.py:14", "sample.py:15", "sample.py:19"]
    kept = {"sample.py": {"onto_the_file_too"}}
    assert _offenders("sample.py", tree, allowed=allowed, kept=kept) == [
        f"sample.py:{_line('json.dump(data, handle, indent=2)')}: onto_the_file: {DUMP}; {HOW}",
        f"sample.py:{_line('frame.to_json(path')}: a_frame_onto_the_path: {TO_JSON}; {HOW}",
    ]


def test_an_exception_that_no_longer_writes_whole_is_said():
    """The swap dropped, or the write back onto the previous file: the entry does not hide it."""
    without_the_swap = ast.parse(SAMPLE.replace('    os.replace(f"{path}.partial", path)\n', ""))
    onto_the_file = ast.parse(SAMPLE.replace('f"{path}.partial"', '"path"'))
    said = f"sample.py:{_line('json.dump(data, handle, indent=2)', 2)}: whole_by_itself is in WHOLE_ALREADY"

    assert _offenders("sample.py", without_the_swap, allowed={"sample.py": {"whole_by_itself"}})[-1].startswith(said)
    assert _offenders("sample.py", onto_the_file, allowed={"sample.py": {"whole_by_itself"}})[-1].startswith(said)


def _line(fragment: str, occurrence: int = 1) -> int:
    """The line of SAMPLE where ``fragment`` stands for the ``occurrence``-th time."""
    return [number for number, text in enumerate(SAMPLE.split("\n"), 1) if fragment in text][occurrence - 1]


if __name__ == "__main__":
    pytest.main([__file__])
