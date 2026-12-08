"""One table of the names of the months, the one ``src/constants/months.py`` holds (T-467, T-488).

The page speaks Spanish, and a month of it is named in Spanish whatever the machine it runs on: ``%b`` of
``strftime`` answers in the locale of the process, and the header of Digest said «Semana del 29 Nov … al 06 Dec …»
inside a sentence in Spanish. Ten tabs of the dashboard had each stopped that with a table of its own, nine with the
abbreviated names and two with the full ones, all the same twelve; T-467 wrote them once, in ``utils.py`` of the
dashboard. Two ETLs held the inverse of them to read the dates of their sources, Cinema and the events of València:
a thirteenth table and a fourteenth (T-488). The names are written once now, in ``src/constants/months.py``, next to
their inverse, and the tabs and the two ETLs read them from there.

This guard reads the source, as ``Tests/unit/test_dashboard_log_types.py`` does: the syntax tree of every module under
``src`` but the table is walked, and a tuple, a list, a dictionary or a set literal that holds three or more of the
names fails, with its module, its line and the names it holds. A module of ``ALLOWED`` holds names that are not the
page's, and says why: the months in English spell eight of the twelve the same. What each tab prints did not change:
the tests that pin it were not touched by T-467 nor by T-488, and are its proof.

Two tabs read the table under a name of their own, ``_MONTHS`` of Metrics (``Tests/unit/test_metrics_language.py``
reads it) and ``_MONTHS`` of Valencia: a test pins that each of those names is the table itself, never a copy of it.
"""

import ast
from importlib import import_module
from pathlib import Path

import pytest

from src.constants import months

CHECKOUT = Path(__file__).resolve().parents[3]
SOURCE = CHECKOUT / "src"
THE_TABLE = "constants/months.py"  # where the names are written, relative to src
# The twelve names as the page prints them: abbreviated («6 dic 2026 04:30») and in full («miércoles 6 de enero»).
ABBREVIATED = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
FULL = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre")
NAMES = frozenset(ABBREVIATED + FULL)
A_COPY = 3  # the names a literal holds that make it a table: «mar» is a Tuesday as well, and two names prove nothing
# Names of months that are English alone: a literal that holds one of them is the months in English, where eight of the twelve are spelled like the Spanish ones.
ENGLISH_ALONE = frozenset({"jan", "apr", "aug", "dec"})
# (the tab, the name it keeps for the table, the table of ``months`` that it is)
KEPT = [("metrics_tab", "_MONTHS", "MONTHS_ES"), ("valencia_events_new_tab", "_MONTHS", "MONTHS_FULL_ES")]
# (the ETL, the name it keeps for the inverse of the table, the forms it adds: the ones its sources print in Valencian or in English)
INVERSE = [
    ("src.etl.cinema.common", "SPANISH_MONTHS", {"gen": 1, "marc": 3, "mai": 5, "set": 9, "des": 12}),
    # The events of València read "des" since T-498: December in Valencian, as Cinema does; the word "desde" is no month there.
    ("src.etl.news.valencia_events.dates", "_MONTH_PREFIXES", {"jan": 1, "gen": 1, "apr": 4, "mai": 5, "aug": 8, "set": 9, "dec": 12, "des": 12}),
]
# A module that holds the months in English, with why. An entry whose module holds no such literal any more fails too: it is removed.
ALLOWED = {"etl/news/news_get_futuretools.py": "the months in English, for a feed that writes them so: jan, apr, aug and dec are among its names"}


def _strings_in(node: ast.AST) -> list[str]:
    """Every string of ``node`` and of everything inside it, each once, in the order they are written."""
    return list(dict.fromkeys(child.value for child in ast.walk(node) if isinstance(child, ast.Constant) and isinstance(child.value, str)))


def _names_in(node: ast.AST) -> list[str]:
    """The names of months among the strings of ``node``, each once, in the order they are written."""
    return [text for text in _strings_in(node) if text in NAMES]


def _in_english(node: ast.AST) -> bool:
    """Whether the literal holds a name of a month that is English alone."""
    return any(text in ENGLISH_ALONE for text in _strings_in(node))


def _tables(tree: ast.AST) -> list[ast.AST]:
    """Every literal of the tree that holds ``A_COPY`` or more names of months: a copy of the table, or the months in English.

    A tuple, a list, a dictionary or a set that begins on a line, and holds them directly or through the literals inside
    it: a list of twelve pairs holds twelve, and so does a dictionary whose keys are the names.
    """
    return [node for node in ast.walk(tree) if isinstance(node, (ast.Tuple, ast.List, ast.Dict, ast.Set)) and len(_names_in(node)) >= A_COPY]


def _copies(tree: ast.AST) -> list[tuple[int, list[str]]]:
    """Where ``tree`` holds a copy of the table: (the line, the names it holds), a line once.

    Two literals on one line are said once, by the one that holds more.
    """
    held: dict[int, list[str]] = {}  # a line -> the most names a literal that begins on it holds
    for node in _tables(tree):
        names = _names_in(node)
        held[node.lineno] = max(held.get(node.lineno, []), names, key=len)
    return sorted(held.items())


def _relative(path: Path) -> str:
    return path.relative_to(SOURCE).as_posix()


def _modules() -> list[Path]:
    """Every module under ``src`` but the one that holds the table."""
    return sorted(path for path in SOURCE.rglob("*.py") if "__pycache__" not in path.parts and _relative(path) != THE_TABLE)


@pytest.mark.parametrize("path", _modules(), ids=_relative)
def test_no_module_holds_a_copy_of_the_months(path: Path) -> None:
    copies = _copies(ast.parse(path.read_text(encoding="utf-8")))
    assert not copies or _relative(path) in ALLOWED, "\n".join(f"{_relative(path)}:{line}: {len(names)} names of months in one literal: {', '.join(names)}" for line, names in copies)


@pytest.mark.parametrize("module", sorted(ALLOWED))
def test_an_allowed_module_still_holds_the_months_in_english(module: str) -> None:
    """The entry says so: the module holds a literal with names of months, and every one of them is the months in English. Else the entry goes out."""
    literals = _tables(ast.parse((SOURCE / module).read_text(encoding="utf-8")))
    assert literals, f"{module} holds no names of months any more: remove its entry"
    english_alone = [_names_in(node) for node in literals if not _in_english(node)]
    assert not english_alone, f"{module} holds a literal of the names of the page: {english_alone}"


def test_the_guard_reads_every_module_under_src_but_the_table() -> None:
    """The table is where the guard does not look, and it is a module of the tree: nothing else is left out."""
    every = {path.relative_to(SOURCE).as_posix() for path in SOURCE.rglob("*.py") if "__pycache__" not in path.parts}
    assert len(every) > 300, len(every)
    assert THE_TABLE in every
    assert {_relative(path) for path in _modules()} == every - {THE_TABLE}


def test_the_one_table_is_the_months_of_the_page() -> None:
    """Twelve abbreviated names and twelve in full, the same twelve in the same order, and the inverse of the first: the name, its number."""
    assert months.MONTHS_ES == ABBREVIATED
    assert months.MONTHS_FULL_ES == FULL
    assert months.MONTH_NUMBER_ES == dict(zip(ABBREVIATED, range(1, 13), strict=True))


@pytest.mark.parametrize(("tab", "kept", "table"), KEPT)
def test_a_name_a_tab_keeps_for_the_table_is_the_table(tab: str, kept: str, table: str) -> None:
    """The name is the table itself, the same object: a copy of the names could come back under it."""
    assert getattr(import_module(f"src.web.dashboard.components.{tab}"), kept) is getattr(months, table)


@pytest.mark.parametrize(("module", "kept", "forms"), INVERSE)
def test_an_etl_reads_the_page_and_adds_the_forms_of_its_sources(module: str, kept: str, forms: dict[str, int]) -> None:
    """Cinema and the events of València had a copy of the twelve each: they read the one table now, and add the Valencian or the English forms their sources print."""
    assert getattr(import_module(module), kept) == {**months.MONTH_NUMBER_ES, **forms}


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
BY_NAME = {"ene": 1, "feb": 2, "mar": 3}
A_SET = {"ene", "feb", "mar"}
'''

COPIES = [
    (2, ["ene", "feb", "mar"]),  # three in a tuple
    (3, ["enero", "febrero", "marzo"]),  # three in a list, the full names
    (4, ["ene", "feb", "mar", "abr"]),  # a list of pairs: the names are held through the pairs
    (8, ["ene", "feb", "mar", "abr", "may"]),  # the list holds five, through its two tuples; said once, by the list
    (9, ["ene", "feb", "mar"]),  # a dictionary whose keys are the names
    (10, ["ene", "feb", "mar"]),  # a set
]


def test_the_guard_fails_on_a_table_and_on_nothing_else() -> None:
    """Three names in a tuple, in a list, in a list of pairs, in a list of tuples, in a dictionary or in a set fail; a weekday that is also a month, two names and a sentence do not."""
    assert _copies(ast.parse(SAMPLE)) == COPIES


def test_the_months_in_english_are_told_from_a_copy() -> None:
    """Eight of the twelve are spelled the same in English: a literal that holds jan, apr, aug or dec is the months in English, and one without them is a copy of the page."""
    english = ast.parse('MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6}\n')
    assert len(_tables(english)) == 1 and all(_in_english(node) for node in _tables(english))
    copy = ast.parse('MONTHS = {"ene": 1, "feb": 2, "mar": 3}\n')
    assert len(_tables(copy)) == 1 and not any(_in_english(node) for node in _tables(copy))


def test_the_guard_finds_nothing_in_a_module_without_a_table() -> None:
    """A name read from the table, and a table built from it, hold no literal of the names."""
    assert _copies(ast.parse("MONTH = MONTHS_ES[3]\nWEEKDAYS = ('lun', 'mar')\nNUMBER = {name: number for number, name in enumerate(MONTHS_ES, 1)}\n")) == []


def test_one_name_written_three_times_is_not_a_table() -> None:
    """A table names three months; one month written three times names one."""
    assert _copies(ast.parse("SEEN = ('ene', 'ene', 'ene')\n")) == []
