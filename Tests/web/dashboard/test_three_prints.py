"""The three prints that stayed in the dashboard go through the loggers of their modules (T-453).

T-422 passed the prints of an error to the logger of each module; three lines stayed. The one date reader of the tabs
(``utils.py``) said on the console, with no level, every date it could not read: it is a DEBUG line of the logger of
its module now, with the same words (the date stays cut at 50 characters). The two blocks under
``if __name__ == "__main__":`` of Knowledge Garden and of Shortcuts say what their standalone run is about to do:
the same lines, at INFO, through the logger each module already takes when it is imported.

The reader is driven and what it said is read on both sides, as ``test_log_types_*`` do. The two blocks are read as
source, as the two guardians of the dashboard are, since nothing runs them here. Nothing under ``data/`` is read or
written: the dates are ones no format of the reader knows.
"""

import ast
import logging
from pathlib import Path
from types import ModuleType

import pytest

from src.web.dashboard import utils as dashboard_utils
from src.web.dashboard.components import knowledge_garden_tab, shortcuts_tab
from Tests.web.dashboard import log_types_support as say

# A date no format of the reader knows, and one longer than the 50 characters the line keeps: what the line says.
UNREAD = [
    ("yesterday", "Debug (Games): Could not parse date: 'yesterday'"),
    ("x" * 60, f"Debug (Games): Could not parse date: '{'x' * 50}...'"),
]


@pytest.mark.parametrize(("date", "line"), UNREAD, ids=["a word", "longer than fifty characters"])
def test_a_date_the_reader_cannot_read_is_one_debug_line_of_its_logger(date: str, line: str, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """T-453: ``web/dashboard/utils.py`` says at DEBUG, through ``logger``, a date it cannot read, and nothing on the console."""
    said, parsed = say.what_was_said(dashboard_utils, lambda: dashboard_utils.parse_date_universal(date, "Games"), caplog, capsys)

    assert parsed is None
    assert said.lines == [(logging.DEBUG, line)]
    assert said.printed == []


# What each standalone block says, as its source writes the argument of the call: the words stay and the level is INFO.
STANDALONE = [
    (
        knowledge_garden_tab,
        [
            '"Running standalone test for knowledge_garden_tab.py..."',
            'f"Displaying max {MAX_ARTICLES_PER_SOURCE} articles per tab, sorted by date."',
            '"Expected knowledge JSON files relative to project root, e.g., data/futuretools/futuretoolsnews.json"',
            '"Check console for warnings about missing files or parsing errors, especially date parsing."',
        ],
    ),
    (shortcuts_tab, ['"Running standalone test for shortcuts_tab.py on port 8051..."']),
]


def _tree_of(module: ModuleType) -> tuple[str, ast.Module]:
    """The source of ``module`` and its tree."""
    source = Path(module.__file__).read_text(encoding="utf-8")
    return source, ast.parse(source)


def _standalone_block(tree: ast.Module) -> ast.Module:
    """The ``if __name__ == "__main__":`` block of ``tree``, as a module of its own: what runs when the tab is started alone."""
    (guard,) = [node for node in tree.body if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and any(isinstance(value, ast.Constant) and value.value == "__main__" for value in node.test.comparators)]
    return ast.Module(body=guard.body, type_ignores=[])


@pytest.mark.parametrize(("module", "lines"), STANDALONE, ids=["knowledge_garden_tab", "shortcuts_tab"])
def test_the_standalone_block_of_a_tab_says_what_it_is_about_to_do_through_its_logger(module: ModuleType, lines: list[str]) -> None:
    """T-453: no ``print`` under the block; each line is a call of the logger the module takes at import, at INFO, with the same words."""
    source, tree = _tree_of(module)
    taken_at_import = [ast.unparse(node) for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "logger" for target in node.targets)]
    said = [(ast.unparse(node.func), ast.get_source_segment(source, node.args[0])) for node in ast.walk(_standalone_block(tree)) if isinstance(node, ast.Call) and node.args and ast.unparse(node.func).split(".")[0] in ("print", "logger")]

    assert taken_at_import == ["logger = get_logger(__name__)"]
    assert said == [("logger.info", line) for line in lines]
