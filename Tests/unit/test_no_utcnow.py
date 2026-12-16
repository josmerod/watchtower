"""No ``utcnow()`` remains under ``src/`` nor in the root scripts (T-243).

``datetime.utcnow()`` is obsolete since Python 3.12. In 3.11, the floor, nothing warns; in 3.13, the container and this
machine, every call raises a ``DeprecationWarning`` that the suite's filter hides, so nothing said it for months. The calls are
gone, replaced by ``utc_now()`` from ``src.utils.datetime_utils``, and this reads the code so that none comes back.

Comments and strings may still name it: they are not code, and the helper's docstring says why the call went.
"""

import ast
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
ROOT_SCRIPTS = ("run_all_etl_orchestrator.py", "run_backup.py", "run_watchtower_dashboard.py")


def _modules():
    """Every module under ``src/`` and the root scripts."""
    for path in sorted((CHECKOUT / "src").rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path
    for name in ROOT_SCRIPTS:
        yield CHECKOUT / name


def _utcnow_in_code(tree: ast.AST) -> list[int]:
    """The lines of a tree that name ``utcnow`` in code: a call, a reference, or an import."""
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.alias):
            name = node.name
        else:
            continue
        if name == "utcnow":
            lines.append(node.lineno)
    return sorted(lines)


def test_no_utcnow_under_src_nor_in_the_root_scripts():
    """Every module of ``src/`` and the three root scripts, read as code."""
    offenders = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line in _utcnow_in_code(tree):
            offenders.append(f"{path.relative_to(CHECKOUT).as_posix()}:{line}: utcnow() is obsolete since Python 3.12; utc_now() from src.utils.datetime_utils gives the same naive time")

    assert not offenders, "\n".join(offenders)


def test_the_guard_sees_the_call_and_only_the_call():
    """A call, a reference and an import are code; a comment and a string are not."""
    flagged = """
import logging
from datetime import utcnow                      # line 3: an import

LOGGER = logging.getLogger(__name__)

def later():
    return datetime.utcnow()                     # line 8: a call, in a function

CLOCK = datetime.utcnow                           # line 10: a reference, passed around
# datetime.utcnow() in a comment: not code
NOTE = "datetime.utcnow() in a string: not code"
"""
    tree = ast.parse(flagged)
    assert _utcnow_in_code(tree) == [3, 8, 10]
