"""The warning filters of ``pyproject.toml`` silence what they mean to silence, and the reason of the odd line is on record (T-263)."""

import builtins
import re
import tomllib
import warnings
from pathlib import Path

from starlette.exceptions import StarletteDeprecationWarning

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
# What starlette.testclient says when httpx2 is missing and it falls back to httpx: the same text from 1.2.0 to 1.10.0.
MESSAGE = "Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead."


def filters_of_pyproject() -> list[str]:
    """The ``filterwarnings`` lines of the pytest section, as written."""
    with PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)["tool"]["pytest"]["ini_options"]["filterwarnings"]


def seen_under(specifications: list[str]) -> list[str]:
    """The messages of the warnings that one record of ``MESSAGE`` raises once ``specifications`` are applied.

    As pytest does it: everything shown, then the lines of the file in their order, each one taking precedence over the
    ones before it. A line is ``action:message:category:module:line``; the file uses the two-field and the three-field
    forms with a builtin category, the message taken literally.
    """
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        for specification in specifications:
            action, message, category = (specification.split(":") + ["", "", ""])[:3]
            warnings.filterwarnings(action, re.escape(message), getattr(builtins, category, Warning))
        warnings.warn(MESSAGE, StarletteDeprecationWarning, stacklevel=2)
    return [str(record.message) for record in seen]


def test_the_warning_is_not_a_deprecation_warning():
    """Why it got through ``ignore::DeprecationWarning``: ``StarletteDeprecationWarning`` inherits from ``UserWarning``.

    The moment it fires has nothing to do with it: a filter matches on category, whenever the warning comes.
    """
    assert issubclass(StarletteDeprecationWarning, UserWarning)
    assert not issubclass(StarletteDeprecationWarning, DeprecationWarning)
    assert seen_under(["ignore::DeprecationWarning", "ignore::PendingDeprecationWarning"]) == [MESSAGE]


def test_the_filters_of_pyproject_silence_it():
    """The line is live: it matches the message starlette emits today.

    An upgrade that changes the message fails this, and the line is then updated or dropped, the day ``httpx2`` is in
    the dev dependencies.
    """
    assert seen_under(filters_of_pyproject()) == []
