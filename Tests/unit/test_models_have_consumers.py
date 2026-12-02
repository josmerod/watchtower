"""Every class of ``src/models/`` is reached from somewhere else (T-309).

Until 2026-12-02 twenty classes under ``src/models/`` were named by nothing but the document that described them,
``museums.py`` whole among them. This reads the code: a class is reached when a live class, a function or a constant
of its module uses it (a field's type, a base class) or when any other file under ``src/``, ``Tests/``, ``scripts/``
and ``deployment/`` names it. A test counts: a model its tests exercise is maintained.
"""

import ast
import re
from collections import Counter
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
MODELS = CHECKOUT / "src" / "models"
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*\b")


def _unreached() -> list[str]:
    """``module.py:ClassName`` for every class nothing reaches."""
    files = [path for folder in ("src", "Tests", "scripts", "deployment") for path in (CHECKOUT / folder).rglob("*.py") if "__pycache__" not in path.parts]
    files += list(CHECKOUT.glob("*.py"))
    names_of = {path: set(IDENTIFIER.findall(path.read_text(encoding="utf-8"))) for path in files}
    everywhere = Counter()
    for names in names_of.values():
        everywhere.update(names)
    unreached = []
    for module in sorted(MODELS.glob("*.py")):
        text = module.read_text(encoding="utf-8")
        tree = ast.parse(text)
        classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
        if not classes:
            continue

        def used_in(nodes: list[ast.AST]) -> set[str]:
            found = set()
            for node in nodes:
                for inner in ast.walk(node):
                    if isinstance(inner, ast.Name):
                        found.add(inner.id)
                    elif isinstance(inner, ast.Attribute):
                        found.add(inner.attr)
            return found & set(classes)

        live = {name for name in classes if everywhere[name] > (1 if name in names_of[module] else 0)}
        live |= used_in([node for node in tree.body if not isinstance(node, ast.ClassDef)])
        frontier = list(live)
        while frontier:
            live |= used_in([classes[frontier.pop()]]) - live
        unreached += [f"{module.name}:{name}" for name in sorted(classes) if name not in live]
    return unreached


def test_every_model_class_is_reached_from_somewhere_else():
    assert _unreached() == []
