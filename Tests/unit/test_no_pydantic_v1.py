"""No idiom of Pydantic 1 remains under ``src/`` (T-313).

The repository runs on Pydantic 2, and each leftover of v1 costs a ``PydanticDeprecatedSince20`` at import that the
suite's filter hides: ``@validator`` and ``@root_validator``, the class-based ``config``, ``BaseSettings`` imported
from ``pydantic``, and the ``parse_obj`` family. The last ones went on 2026-12-02; this reads the code so that none
comes back, in the way of ``test_no_utcnow.py``.

Comments and strings may still name them: they are not code.
"""

import ast
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
V1_FROM_PYDANTIC = {"validator", "root_validator", "validate_arguments", "BaseSettings"}
V1_METHODS = {"parse_obj", "parse_raw", "parse_file", "from_orm"}


def _modules():
    """Every module under ``src/``."""
    for path in sorted((CHECKOUT / "src").rglob("*.py")):
        if "__pycache__" not in path.parts:
            yield path


def _v1_in_code(tree: ast.AST) -> list[tuple[int, str]]:
    """``(line, what)`` for every idiom of v1 in a tree."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "pydantic":
            found += [(node.lineno, f"from pydantic import {alias.name}") for alias in node.names if alias.name in V1_FROM_PYDANTIC]
        elif isinstance(node, ast.ClassDef) and node.name == "Config":
            found.append((node.lineno, "class Config: the config of Pydantic 1, model_config in Pydantic 2"))
        elif isinstance(node, ast.Attribute) and node.attr in V1_METHODS:
            found.append((node.lineno, f".{node.attr}(): the parse family of Pydantic 1"))
    return sorted(set(found))


def test_no_idiom_of_pydantic_v1_under_src():
    """Every module of ``src/``, read as code."""
    offenders = []
    for path in _modules():
        for line, what in _v1_in_code(ast.parse(path.read_text(encoding="utf-8"))):
            offenders.append(f"{path.relative_to(CHECKOUT).as_posix()}:{line}: {what}")
    assert not offenders, "\n".join(offenders)


def test_the_guard_sees_the_idioms_and_only_the_idioms():
    """Each idiom is flagged where it is, and a comment or a string that names it is not."""
    flagged = """
from pydantic import BaseModel, validator                 # line 2: an import

class Config:                                            # line 4: a class-based config
    arbitrary_types_allowed = True

class Item(BaseModel):
    pass

def load(raw):
    return Item.parse_raw(raw)                           # line 11: the parse family

# @validator("x") and class Config: in a comment: not code
NOTE = "Item.parse_obj(item) in a string: not code"
NAMES = {"parse_raw": 1, "validator": 2}                 # dict keys, not attributes: not code
"""
    assert _v1_in_code(ast.parse(flagged)) == [(2, "from pydantic import validator"), (4, "class Config: the config of Pydantic 1, model_config in Pydantic 2"), (11, ".parse_raw(): the parse family of Pydantic 1")]
