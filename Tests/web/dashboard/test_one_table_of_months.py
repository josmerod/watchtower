"""One table of the names of the months, the one ``utils.py`` of the dashboard holds (T-467).

The page speaks Spanish, and a month of it is named in Spanish whatever the machine it runs on: ``%b`` of
``strftime`` answers in the locale of the process, and the header of Digest said «Semana del 29 Nov … al 06 Dec …»
inside a sentence in Spanish. Ten tabs had each stopped that with a table of its own, nine with the abbreviated
names and two with the full ones, all the same twelve.

The names are written once now, ``MONTHS_ES`` and ``MONTHS_FULL_ES`` of ``src/web/dashboard/utils.py``, and every tab
reads them from there. This guard reads the source, as ``Tests/unit/test_dashboard_log_types.py`` does: the syntax
tree of every module under ``src/web/dashboard`` is walked, and outside ``utils.py`` a tuple or a list literal that
holds three or more of the names fails, with its module, its line and the names it holds. What each tab prints did
not change: the tests that pin it were not touched by T-467 and are its proof.

Two tabs read the table under a name of their own, ``_MONTHS`` of Metrics (``Tests/unit/test_metrics_language.py``
reads it) and ``_MONTHS`` of Valencia: a test pins that each of those names is the table itself, never a copy of it.
"""

import ast
from importlib import import_module
from pathlib import Path

import pytest

from src.web.dashboard import utils

CHECKOUT = Path(__file__).resolve().parents[3]
DASHBOARD = CHECKOUT / "src" / "web" / "dashboard"
THE_TABLE = "utils.py"  # where the names are written, relative to the dashboard
# The twelve names as the page prints them: abbreviated («6 dic 2026 04:30») and in full («miércoles 6 de enero»).
ABBREVIATED = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
FULL = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
NAMES = frozenset(ABBREVIATED + FULL)
A_COPY = 3  # the names a literal holds that make it a table: «mar» is a Tuesday as well, and two names prove nothing

# (the tab, the name it keeps for the table, the table of ``utils`` that it is)
KEPT = [("metrics_tab", "_MONTHS", "MONTHS_ES"), ("valencia_events_new_tab", "_MONTHS", "MONTHS_FULL_ES")]


def _names_in(node: ast.AST) -> list[str]:
    """The names of months among the string constants of ``node`` and of everything inside it, each once, in the order they are written."""
    return list(dict.fromkeys(child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value in NAMES))


def _copies(tree: ast.AST) -> list[tuple[int, list[str]]]:
    """Where ``tree`` holds a copy of the table: (the line, the names it holds), a line once.

    A line fails when a tuple or a list literal that begins on it holds ``A_COPY`` or more names, directly or through
    the literals inside it: a list of twelve pairs holds twelve. Two such literals on one line are said once, by the
    one that holds more.
    """
    held: dict[int, list[str]] = {}  # a line -> the most names a literal that begins on it holds
    for node in ast.walk(tree):
        if isinstance(node, (ast.Tuple, ast.List)):
            names = _names_in(node)
            if len(names) >= A_COPY:
                held[node.lineno] = max(held.get(node.lineno, []), names, key=len)
    return sorted(held.items())


def _modules() -> list[Path]:
    """Every module of the dashboard but the one that holds the table: the components, ``app.py`` and the rest."""
    return sorted(path for path in DASHBOARD.rglob("*.py") if "__pycache__" not in path.parts and _relative(path) != THE_TABLE)


def _relative(path: Path) -> str:
    return path.relative_to(DASHBOARD).as_posix()


@pytest.mark.parametrize("path", _modules(), ids=_relative)
def test_no_module_holds_a_copy_of_the_months(path: Path) -> None:
    copies = _copies(ast.parse(path.read_text(encoding="utf-8")))
    assert not copies, "\n".join(f"{_relative(path)}:{line}: {len(names)} names of months in one literal: {', '.join(names)}" for line, names in copies)


def test_the_guard_reads_every_module_of_the_dashboard_but_the_table() -> None:
    """The table is where the guard does not look, and it is a module of the tree: nothing else is left out."""
    every = {path.relative_to(DASHBOARD).as_posix() for path in DASHBOARD.rglob("*.py") if "__pycache__" not in path.parts}
    assert THE_TABLE in every
    assert {_relative(path) for path in _modules()} == every - {THE_TABLE}


def test_the_one_table_is_the_months_of_the_page() -> None:
    """``utils.py`` holds the two tables this guard looks for by name: twelve abbreviated names and twelve in full, the same twelve in the same order."""
    assert utils.MONTHS_ES == ABBREVIATED
    assert utils.MONTHS_FULL_ES == FULL


@pytest.mark.parametrize(("tab", "kept", "table"), KEPT)
def test_a_name_a_tab_keeps_for_the_table_is_the_table(tab: str, kept: str, table: str) -> None:
    """The name is the table of ``utils`` itself, the same object: a copy of the names could come back under it."""
    assert getattr(import_module(f"src.web.dashboard.components.{tab}"), kept) is getattr(utils, table)


# --- The guard itself, on a sample module ---

# Made up for these tests: what a copy of the table looks like, and what is not one.
SAMPLE = '''
ABBREVIATED = ("ene", "feb", "mar")
FULL = ["enero", "febrero", "marzo"]
PAIRS = [("ene", 1), ("feb", 2), ("mar", 3), ("abr", 4)]
WEEKDAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
TWO = ("ene", "feb")
TEXT = "ene feb mar"
NESTED = [("ene", "feb", "mar"), ("abr", "may")]
'''

COPIES = [
    (2, ["ene", "feb", "mar"]),  # three in a tuple
    (3, ["enero", "febrero", "marzo"]),  # three in a list, the full names
    (4, ["ene", "feb", "mar", "abr"]),  # a list of pairs: the names are held through the pairs
    (8, ["ene", "feb", "mar", "abr", "may"]),  # the list holds five, through its two tuples; said once, by the list
]


def test_the_guard_fails_on_a_table_and_on_nothing_else() -> None:
    """Three names in a tuple, in a list, in a list of pairs or in a list of tuples fail; a weekday that is also a month, two names, a sentence and a tuple of two do not."""
    assert _copies(ast.parse(SAMPLE)) == COPIES


def test_the_guard_finds_nothing_in_a_module_without_a_table() -> None:
    assert _copies(ast.parse("MONTH = MONTHS_ES[3]\nWEEKDAYS = ('lun', 'mar')\n")) == []


def test_one_name_written_three_times_is_not_a_table() -> None:
    """A table names three months; one month written three times names one."""
    assert _copies(ast.parse("SEEN = ('ene', 'ene', 'ene')\n")) == []
