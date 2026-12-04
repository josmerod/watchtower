"""The rules of the dashboard's sheets, read the way a browser groups them: under their at-rules, in the order of the sheet.

Shared by the tests that pin what the sheets declare (`test_important_flags.py`, `test_visual_refresh_guards.py`). It is
a reader for the sheets as they are written — comments, at-rules with blocks of their own, strings without braces — not a
parser of everything CSS allows.
"""

import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

FLAG = re.compile(r"!\s*important", re.IGNORECASE)
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


class Rule(NamedTuple):
    """A rule of a sheet."""

    selectors: list[str]
    declarations: dict[str, str]
    context: str  # "" at the top level; otherwise the at-rules it sits under, the outermost first
    position: int  # the offset of its opening brace once comments are gone: the later in the sheet, the larger


def is_flagged(value: str | None) -> bool:
    """Whether a declaration carries `!important`, however it is spaced or cased."""
    return bool(value) and FLAG.search(value) is not None


def value_of(value: str | None) -> str:
    """A declaration's value without its flag, lowercased; empty when the declaration is not there."""
    return FLAG.sub("", value or "").strip().lower()


def flags_of(text: str) -> int:
    """The `!important` of a sheet's text outside its comments, however each is spaced or cased."""
    return len(FLAG.findall(COMMENT.sub("", text)))


def _block(text: str, opening: int) -> tuple[str, int]:
    """The body of the block that opens at `opening`, and the offset right after its closing brace."""
    depth, index, quote = 1, opening + 1, ""
    while index < len(text) and depth:
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        index += 1
    end = index - 1 if depth == 0 else index
    return text[opening + 1 : end], index


def _split_selectors(text: str) -> list[str]:
    """The selectors of a list, split on the commas outside its parentheses, their whitespace run together.

    `:is(div, span)` holds commas of its own: a plain split turns it into two selectors.
    """
    selectors, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            selectors.append(text[start:index])
            start = index + 1
    selectors.append(text[start:])
    return [" ".join(selector.split()) for selector in selectors if selector.strip()]


def _declarations(body: str) -> dict[str, str]:
    declarations = dict(part.strip().split(":", 1) for part in body.split(";") if ":" in part)
    return {name: value.strip() for name, value in declarations.items()}


def rules_of_text(css: str, context: str = "", offset: int = 0) -> list[Rule]:
    """Every rule of a stretch of CSS whose comments are gone, in reading order."""
    rules: list[Rule] = []
    index = start = 0
    quote = ""
    while index < len(css):
        char = css[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "{":
            prelude = " ".join(css[start:index].split())
            body, end = _block(css, index)
            if prelude.startswith("@") and "{" in body:
                # A group at-rule (@media, @supports, @keyframes): the blocks under it are rules of its own.
                rules += rules_of_text(body, f"{context} {prelude}".strip(), offset + index + 1)
            else:
                rules.append(Rule(_split_selectors(prelude), _declarations(body), context, offset + index))
            index = start = end
            continue
        index += 1
    return rules


@lru_cache(maxsize=None)
def rules_in_context(stylesheet: Path) -> list[Rule]:
    """Every rule of a sheet as a `Rule`: comments gone, under its at-rules, in reading order."""
    return rules_of_text(COMMENT.sub("", stylesheet.read_text(encoding="utf-8")))


def rules_of(stylesheet: Path) -> list[tuple[list[str], dict[str, str]]]:
    """Every rule of a sheet as (selectors, declarations)."""
    return [(rule.selectors, rule.declarations) for rule in rules_in_context(stylesheet)]


def rules_matching(stylesheet: Path, selector_part: str) -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of every rule with `selector_part` among its selectors."""
    return [(selector, rule.declarations) for rule in rules_in_context(stylesheet) for selector in rule.selectors if selector_part in selector]


def rules_where(stylesheet: Path, selector_part: str, **declared: str) -> list[Rule]:
    """The rules with `selector_part` among their selectors whose declarations carry exactly these values, flags off."""
    return [
        rule
        for rule in rules_in_context(stylesheet)
        if any(selector_part in selector for selector in rule.selectors) and all(value_of(rule.declarations.get(name)) == value for name, value in declared.items())
    ]


def flagged_declarations(stylesheet: Path) -> list[str]:
    """Every declaration of a sheet that carries the flag, in reading order, as `[@media …]selector list{property}`.

    One entry per flag: the count of `flags_of` on the same sheet, unless a declaration holds the word twice.
    """
    return [f"{rule.context} {selectors}{{{name}}}" if rule.context else f"{selectors}{{{name}}}" for rule in rules_in_context(stylesheet) for selectors in [", ".join(rule.selectors)] for name, value in rule.declarations.items() if is_flagged(value)]
