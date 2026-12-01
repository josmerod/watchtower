"""`style.css` paints by concrete selector.

Until T-253 the sheet painted every element dark with four blanket rules under
`!important` (`*`, the structural elements, a `:not()` chain, the grid columns),
and `zz_visual_refresh.css` needed rules of matching specificity to paint
anything else. These tests pin what replaced them: the page colour and the text
colour come from `html`, `body` and the Bootstrap variables on `:root`, nothing
universal paints, and the chain is gone from both sheets.
"""

import re
from pathlib import Path

from src.utils.file_system import get_project_root

ASSETS = Path(get_project_root()) / "src" / "web" / "dashboard" / "assets"
LEGACY_SHEET = ASSETS / "style.css"
FINAL_SHEET = ASSETS / "zz_visual_refresh.css"

RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
# The chain that gave a selector the specificity of the blanket background rule.
BLANKET_CHAIN = ":not(.table):not(.alert):not(.card):not(.nav-tabs)"
# A background, or the colour of the text.
PAINT = ("background", "background-color", "color")
# What a universal rule may set: layout, and the end of motion when the visitor asks for it.
UNIVERSAL_ALLOWED = {"box-sizing", "animation-duration", "animation-iteration-count", "scroll-behavior", "transition-duration"}
# The elements that carry the page: everything else that is a bare tag, a row or a column inherits.
PAGE = {"html", "body"}


def _split_selectors(text: str) -> list[str]:
    """The selectors of a list, split on the commas outside its parentheses."""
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
    return [selector.strip() for selector in selectors if selector.strip()]


def rules_of(stylesheet: Path) -> list[tuple[str, dict[str, str]]]:
    """(selector, declarations) of every rule of a sheet, comments stripped, the selectors of a list apart."""
    css = re.sub(r"/\*.*?\*/", "", stylesheet.read_text(encoding="utf-8"), flags=re.S)
    css = re.sub(r'@import\s+(?:url\([^)]*\)|"[^"]*")[^;]*;', "", css)  # a statement, not a rule: left in, it prefixes the selector that follows it
    rules = []
    for selector_list, body in RULE.findall(css):
        # The first rule inside a media block carries the block's preamble in front of its selector.
        declarations = dict(part.strip().split(":", 1) for part in body.split(";") if ":" in part)
        rules.extend((selector, {name: value.strip() for name, value in declarations.items()}) for selector in _split_selectors(re.sub(r"@media[^{]*\{", "", selector_list)))
    return rules


def _subject(selector: str) -> str:
    """What a selector matches, without its ancestors, its pseudo-classes, its pseudo-elements and its attributes."""
    depth, start = 0, 0
    for index, char in enumerate(selector):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif depth == 0 and char in " >+~":
            start = index + 1
    compound, previous = selector[start:].strip(), None
    while previous != compound:
        previous = compound
        compound = re.sub(r"\[[^\]]*\]", "", compound)
        compound = re.sub(r"::?[\w-]+(\([^()]*(\([^()]*\)[^()]*)*\))?", "", compound).strip()
    return compound


def _is_universal(selector: str) -> bool:
    return _subject(selector) == "*"


def _is_grid_column(selector: str) -> bool:
    return re.fullmatch(r"\.(row|col|col-(sm|md|lg|xl|xxl)?(-\d+|auto)?)", selector) is not None


def _is_bare_type(selector: str) -> bool:
    return re.fullmatch(r"[a-zA-Z][\w-]*", selector) is not None


def _paints(declarations: dict[str, str]) -> list[str]:
    return [name for name in declarations if name in PAINT or name.startswith("background-")]


def test_no_universal_selector_paints():
    """`*` may set box-sizing; under !important it needed a rule of matching specificity to undo, element by element."""
    for stylesheet in (LEGACY_SHEET, FINAL_SHEET):
        offenders = [(selector, sorted(declarations)) for selector, declarations in rules_of(stylesheet) if _is_universal(selector) and set(declarations) - UNIVERSAL_ALLOWED]
        assert not offenders, f"{stylesheet.name}: a universal rule does more than layout: {offenders[:4]}"


def test_the_page_comes_from_the_root_and_the_body():
    """Bootstrap is loaded in its light build: its variables say what it paints unprompted, so they are dark here, once."""
    root = [declarations for selector, declarations in rules_of(LEGACY_SHEET) if selector == ":root"]
    assert root, "style.css has no :root rule"
    assert "--bs-body-bg" in root[0] and "--bs-body-color" in root[0], ":root does not set --bs-body-bg and --bs-body-color"
    body = [declarations for selector, declarations in rules_of(LEGACY_SHEET) if selector == "body"]
    assert body and "background-color" in body[0] and "color" in body[0], "style.css has no body rule with the page colour and the text colour"


def test_no_bare_tag_row_or_column_paints():
    """`div, section, main, article, aside` and the 47 grid classes were blanket rules under another name."""
    offenders = []
    for selector, declarations in rules_of(LEGACY_SHEET):
        painted = _paints(declarations)
        if not painted:
            continue
        if (_is_bare_type(selector) and selector not in PAGE) or _is_grid_column(selector):
            offenders.append((selector, painted))
    assert not offenders, f"style.css paints by bare tag or by grid class: {offenders[:6]}"


def test_the_chain_is_gone():
    """:not(.table):not(.alert):not(.card):not(.nav-tabs) existed to match the blanket rule's specificity."""
    for stylesheet in (LEGACY_SHEET, FINAL_SHEET):
        carriers = [selector for selector, _ in rules_of(stylesheet) if BLANKET_CHAIN in selector]
        assert not carriers, f"{stylesheet.name}: {len(carriers)} selectors still carry the chain: {carriers[:4]}"
