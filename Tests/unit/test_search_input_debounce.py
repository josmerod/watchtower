"""Every search box of the dashboard waits for a pause in typing (T-520).

A box that fires on every key costs a request per key, and each one redraws on the server what the tab shows: in the
Tech Radar the 23 source columns, the plot, the feed and the momentum panel; in Videos the whole feed, filtered and
sorted again. The other search boxes of the dashboard waited already, each with a constant of its own (spec 15, T3);
the radar and Videos were left out, and nothing said so.

The guard reads the source of ``src/web/dashboard`` rather than the rendered tabs: half of the search boxes are built
when their subtab opens, and a walk of a top-level layout never meets them. A search box is a call of
``create_search_input``, an ``Input`` whose id or placeholder says search, buscar or filter (filtrar), or an ``<input>``
a script makes by hand and names so. Each must be given a ``debounce`` that waits: milliseconds, or ``True`` (Enter
or blur).

shortcut: an ``Input`` built from a dict of props (``dbc.Input(**props)``) is not read — today only the helper builds
one, and its call sites are read; upgrade when a second helper does.
"""

import ast
import re
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).resolve().parents[2] / "src" / "web" / "dashboard"
INPUTS = ("dbc.Input", "dcc.Input", "html.Input")
SEARCH_WORDS = re.compile(r"search|buscar|filtr|filter", re.IGNORECASE)
MADE_BY_HAND = re.compile(r"createElement\(\s*(['\"])input\1\s*\)")


def _called(call: ast.Call) -> str:
    """How a call names what it builds: ``dbc.Input``, ``create_search_input``, or nothing."""
    function = call.func
    if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
        return f"{function.value.id}.{function.attr}"
    return function.id if isinstance(function, ast.Name) else ""


def _waits(value, constants: dict) -> bool:
    """Whether a ``debounce`` argument waits: a literal that is true, or the module constant it names when that one is."""
    if isinstance(value, ast.Name):
        value = constants.get(value.id)
    return isinstance(value, ast.Constant) and bool(value.value)


def _unwaited(source: str, where: str) -> list[str]:
    """The search boxes a module defines without a wait, each as ``<module>:<line>``."""
    tree = ast.parse(source)
    constants = {target.id: statement.value for statement in tree.body if isinstance(statement, ast.Assign) for target in statement.targets if isinstance(target, ast.Name)}
    found = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = _called(call)
        given = {keyword.arg: keyword.value for keyword in call.keywords if keyword.arg}
        is_search_box = name == "create_search_input" or (name in INPUTS and any(SEARCH_WORDS.search(ast.get_source_segment(source, given[key]) or "") for key in ("id", "placeholder") if key in given))
        debounce = given.get("debounce", call.args[3] if len(call.args) > 3 else None)  # by keyword, or fourth positionally
        if is_search_box and not _waits(debounce, constants):
            found.append(f"{where}:{call.lineno}")
    return found


def test_every_search_box_waits_for_a_pause_in_typing():
    unwaited = [line for path in sorted(DASHBOARD.rglob("*.py")) for line in _unwaited(path.read_text(encoding="utf-8"), path.relative_to(DASHBOARD).as_posix())]

    assert unwaited == [], "search boxes that fire on every key:\n" + "\n".join(unwaited)


def test_a_search_box_a_script_makes_by_hand_waits_too():
    """The palette's box is made in JavaScript and timed by a ``debounce`` of its own: a script that makes such a box still carries one."""
    unwaited = []
    for path in sorted((DASHBOARD / "assets").rglob("*.js")):
        text = path.read_text(encoding="utf-8")
        makes_a_search_box = any(SEARCH_WORDS.search(text[made.end() : made.end() + 400]) for made in MADE_BY_HAND.finditer(text))
        if makes_a_search_box and not re.search("debounce", text, re.IGNORECASE):
            unwaited.append(path.relative_to(DASHBOARD).as_posix())

    assert unwaited == [], "scripts that make a search box with no debounce:\n" + "\n".join(unwaited)


@pytest.mark.parametrize(
    "source,unwaited",
    [
        ('search = create_search_input("a-search", placeholder="Buscar…")', ["m.py:1"]),  # the helper waits for nothing unless asked
        ('dbc.Input(id="x-search")', ["m.py:1"]),
        ('dbc.Input(id="x-search", debounce=False)', ["m.py:1"]),
        ('dbc.Input(id="x-search", placeholder="Filtrar…")', ["m.py:1"]),
        ('dbc.Input(id="deals-filter", debounce=True)', []),
        ('dbc.Input(id="x-search", placeholder="Buscar…", debounce=MS)\nMS = 0', ["m.py:1"]),  # a constant that waits for nothing
        ('create_search_input(SEARCH_ID, "Buscar en Precios…", debounce=SOME_MS)', ["m.py:1"]),  # a name the module does not define as a literal
        ('dbc.Input(id=spec["search_id"], placeholder=spec["placeholder"], debounce=MS)\nMS = 400', []),
        ('dbc.Input(id=f"{prefix}-search-input", debounce=MS)\nMS = 400', []),
        ('create_search_input(input_id=tab_search_id, placeholder=f"Buscar en {name}…", clear_button=True, debounce=MS)\nMS = 400', []),
        ('create_search_input(SEARCH_ID, "Buscar en Precios…", debounce=DEBOUNCE_MS)\nDEBOUNCE_MS = 300', []),
        ('create_search_input("a-search", "Buscar…", True, 400)', []),  # the wait given positionally, fourth
        ('create_search_input("a-search", "Buscar…", True, False)', ["m.py:1"]),
        ('dbc.Input(id="x-search", debounce=True)', []),
        ('dbc.Input(id="x-search", debounce=400)', []),
        ('dbc.Input(id=f"{prefix}-page-input", type="number")', []),  # a pager's page number: no search box
        ('dbc.Input(id=PORTFOLIO_AMOUNT_INPUT_ID, placeholder="Cantidad (p. ej. 0.5)")', []),
        ('dbc.Input(id="rule-name-input", placeholder="Escribe el nombre de la regla")', []),
        ('input_component = dbc.Input(**input_kwargs)', []),  # the helper's own box: read at each of its call sites
    ],
    ids=[
        "helper-plain",
        "input-plain",
        "input-false",
        "input-filter",
        "filter-id",
        "constant-zero",
        "name-not-a-literal",
        "subscript-id",
        "f-string-id",
        "keyword-id",
        "positional-id",
        "positional-wait",
        "positional-plain",
        "true",
        "milliseconds",
        "page-number",
        "amount",
        "rule-name",
        "props-dict",
    ],
)
def test_what_the_guard_reads(source, unwaited):
    assert _unwaited(source, "m.py") == unwaited
