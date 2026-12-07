"""No line of the dashboard stays behind as a comment in the old form: an error quoted with ``{e}``, or a copy of a function (T-422).

The guardians of T-410 read syntax trees, and a comment is not in one. Three commented lines kept the old form, an
error quoted as ``{e}`` (the message of a failed request, address included); two of them sat in a commented copy of
a loader that lives on below as real code, where nothing runs them and no test reads them.

The modules are read with ``tokenize``, and nothing under ``src`` is imported: only what Python sees as a comment
counts, so a ``#`` inside a string (a colour, an anchor, a docstring) is not one.
"""

import ast
import re
import tokenize
from io import StringIO
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).resolve().parents[2] / "src" / "web" / "dashboard"
MODULES = sorted(DASHBOARD.rglob("*.py"))

# A print or a log call that quotes the error itself
QUOTES_THE_ERROR = re.compile(r"\b(?:print|logger\.\w+)\(.*\{(?:e|str\(e\))(?:![ars])?(?::[^}]*)?\}")
# The first line of a commented copy of a function
DEFINES = re.compile(r"^#\s*(?:async\s+)?def\s+(\w+)\s*\(")


def comments(source: str) -> list[tuple[int, str]]:
    """Every comment of ``source`` with its line, as Python sees them."""
    return [(token.start[0], token.string) for token in tokenize.generate_tokens(StringIO(source).readline) if token.type == tokenize.COMMENT]


def quoting_the_error(source: str) -> list[tuple[int, str]]:
    """The comments that keep a print or a log line quoting the error as ``{e}``."""
    return [(line, text.strip()) for line, text in comments(source) if QUOTES_THE_ERROR.search(text)]


def copies_of_a_function(source: str) -> list[tuple[int, str]]:
    """The comments that open a commented copy of a function the module defines."""
    defined = {node.name for node in ast.walk(ast.parse(source)) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    found = []
    for line, text in comments(source):
        named = DEFINES.match(text)
        if named and named.group(1) in defined:
            found.append((line, text.strip()))
    return found


def named(module: Path, found: list[tuple[int, str]]) -> str:
    return "\n".join(f"{module.relative_to(DASHBOARD).as_posix()}:{line}: {text}" for line, text in found)


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.relative_to(DASHBOARD).as_posix())
def test_no_comment_quotes_an_error_the_old_way(module: Path) -> None:
    """``{e}`` is the message of the error whole: of a failed request, the address it asked for, key included."""
    found = quoting_the_error(module.read_text(encoding="utf-8"))

    assert found == [], named(module, found)


@pytest.mark.parametrize("module", MODULES, ids=lambda module: module.relative_to(DASHBOARD).as_posix())
def test_no_commented_copy_of_a_function_stays(module: Path) -> None:
    """A function that lives on as code has no second version of it in the comments: nothing runs it and no test reads it."""
    found = copies_of_a_function(module.read_text(encoding="utf-8"))

    assert found == [], named(module, found)


# --- The guard itself, on a module written for it ---
# Every comment that must be seen, and everything that looks like one and is not.
SAMPLE = '''
def load():
    """Load it.

    A docstring is a string, not a comment: # print(f"Error: {e}") and # def load(): are not read.
    """
    color = "#fff"  # a hash inside a string is no comment
    address = "https://example.invalid/#print(f'{e}')"  # made up for this test
    return color, address
    # print(f"Error (Deals): Failed to read {file_path}. Error: {e}")
    # logger.error(f"Error loading the data: {str(e)}")
    # logger.warning("nothing here quotes {later}")
    # print("Error: the class of the error")
    # def load():
    #     return []
    # async def load():
    # def unload():  # a function this module does not define
    # the function load() is defined above: prose, not a definition
'''


def line_of(fragment: str) -> int:
    """The line of a comment of the sample: the last place the text is in, since the docstring quotes some of them."""
    return SAMPLE[: SAMPLE.rindex(fragment)].count("\n") + 1


OLD_FORM = ['# print(f"Error (Deals): Failed to read {file_path}. Error: {e}")', "# logger.error(f\"Error loading the data: {str(e)}\")"]
COPIES = ["# def load():", "# async def load():"]


def test_the_guard_sees_the_old_form_and_the_copies_at_their_lines_and_nothing_else() -> None:
    """Each comment it must see is reported at its line. The others are not: a line without the error, a function the module does not define, prose, a docstring, a hash inside a string."""
    assert quoting_the_error(SAMPLE) == [(line_of(text), text) for text in OLD_FORM]
    assert copies_of_a_function(SAMPLE) == [(line_of(text), text) for text in COPIES]


def test_a_hash_inside_a_string_is_not_a_comment() -> None:
    """Python sees eleven comments in the sample; the docstring, the colour and the address are strings."""
    seen = comments(SAMPLE)

    assert [line for line, _ in seen] == [7, 8, 10, 11, 12, 13, 14, 15, 16, 17, 18]
    assert not [text for _, text in seen if "#fff" in text or "example.invalid" in text or 'f"Error: {e}"' in text]
