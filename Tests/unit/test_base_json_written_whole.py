"""The JSON of the base ETL class is written whole, never onto the previous file.

``open(path, "w")`` empties a file before the first byte of its new text is there, so a write that fails in the middle leaves half a
file where the previous one was. Until now ``src/etl/base.py`` wrote five files of JSON that way: the dated run summary and
``run_summary_latest.json``, the per-ETL ``<timestamp>_metrics.json`` and ``latest_metrics.json``, and the output file of
``SimpleETL.load``. The Metrics tab reads the summaries there by exact path. Now each goes through ``write_json_whole``, with the
bytes it always wrote: the helper takes the ``default=str`` the dumps in place used, which writes the datetimes the context of an
error holds.

One write of text is left in place on purpose, and ``WRITTEN_IN_PLACE`` names it: the checkpoint of ``_save_checkpoint``. Its text is
pydantic's (``model_dump_json``), and the helper cannot write it byte for byte: ``json.dump`` writes ``1e-05`` where pydantic writes
``0.00001``, and the bytes of a file written well stay what they are. It moves the day a helper writes text whole.

This guard reads the source, as ``Tests/unit/test_news_json_written_whole.py`` does for ``news``. The behaviour itself is run by
``Tests/etl/test_base_etl_json_whole.py``.
"""

import ast
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[2]
BASE = CHECKOUT / "src" / "etl" / "base.py"

# The functions of the base class that may still write text onto the previous file.
WRITTEN_IN_PLACE = {"_save_checkpoint"}

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_call(node: ast.AST, owner: str, name: str) -> bool:
    """Whether ``node`` is ``owner.name(...)``."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == name and isinstance(node.func.value, ast.Name) and node.func.value.id == owner


def _enclosing(tree: ast.AST, node: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The innermost function of ``tree`` that holds ``node``; a module-level call has none."""
    holders = [function for function in ast.walk(tree) if isinstance(function, FUNCTIONS) and function.lineno <= node.lineno <= function.end_lineno]
    return max(holders, key=lambda function: function.lineno) if holders else None


def _dumps(tree: ast.AST) -> list[tuple[int, str | None, str]]:
    """Every write of JSON text onto a file the module writes itself: its line, the function that holds it and how."""
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _is_call(node, "json", "dump"):
            how = "json.dump onto a file the module opens itself"
        elif isinstance(node.func, ast.Attribute) and node.func.attr in ("write_text", "write", "writelines") and bool(node.args) and _is_call(node.args[0], "json", "dumps"):
            how = "json.dumps handed to write_text, onto the previous file"
        else:
            continue
        holder = _enclosing(tree, node)
        found.append((node.lineno, holder.name if holder else None, how))
    return found


def _writes_text_in_place(tree: ast.AST) -> list[tuple[int, str]]:
    """Every ``write_text`` of the module: its line and the function that holds it."""
    return sorted(
        (node.lineno, holder.name) for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "write_text" and (holder := _enclosing(tree, node))
    )


def _imports_write_json_whole(tree: ast.AST) -> bool:
    return any(isinstance(node, ast.ImportFrom) and node.module == "src.utils.file_system" and any(alias.name == "write_json_whole" for alias in node.names) for node in ast.walk(tree))


def _calls_write_json_whole(tree: ast.AST) -> int:
    return sum(isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "write_json_whole" for node in ast.walk(tree))


def test_no_json_of_the_base_class_is_dumped_onto_the_file_it_opens():
    """A ``json.dump`` onto a file the module opens itself, or a ``json.dumps`` handed to ``write_text``, is a half file waiting to happen."""
    tree = ast.parse(BASE.read_text(encoding="utf-8"))

    assert _dumps(tree) == [], "\n".join(f"base.py:{line}: {how} in {holder}; write_json_whole(path, data) writes whole" for line, holder, how in _dumps(tree))


def test_the_checkpoint_is_the_only_text_still_written_in_place():
    """The functions that call ``write_text`` are the ones in ``WRITTEN_IN_PLACE``, and no others.

    A new write of text onto the previous file shows here, whatever it writes. And the day the checkpoint goes to a helper, the
    entry outlives its function and says so: the list cannot stay after the write is gone.
    """
    tree = ast.parse(BASE.read_text(encoding="utf-8"))
    holders = {holder for _, holder in _writes_text_in_place(tree)}

    assert holders == WRITTEN_IN_PLACE, f"write_text in {sorted(holders)}; in place by design: {sorted(WRITTEN_IN_PLACE)}"


def test_the_base_class_hands_its_json_to_the_helper():
    """The first guard sees a dump; this sees that the five writes went to ``write_json_whole`` and not to a write of another kind."""
    tree = ast.parse(BASE.read_text(encoding="utf-8"))

    assert _imports_write_json_whole(tree), "base.py does not import write_json_whole from src.utils.file_system"
    assert _calls_write_json_whole(tree) >= 5, "the dated summary, the latest one, the dated metrics, the latest one and the output data"


DUMPED = """
import json


def run(self, output_dir):
    (output_dir / "run_summary_latest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    with open(output_dir / "latest.json", "w", encoding="utf-8") as handle:
        json.dump(summary, handle)
    return json.dumps(summary, sort_keys=True)


def load(self, data):
    out = output_dir / "out.json"
    out.write_text(data.model_dump_json(indent=2), encoding="utf-8")
"""


def test_the_guard_sees_the_dumps_and_names_the_functions_that_write_text():
    """A dump handed to ``write_text`` and one onto an open file are code; a ``json.dumps`` that goes nowhere is not. Every ``write_text``
    counts, of JSON or not, with the function that holds it."""
    tree = ast.parse(DUMPED)

    assert _dumps(tree) == [(6, "run", "json.dumps handed to write_text, onto the previous file"), (11, "run", "json.dump onto a file the module opens itself")]
    assert _writes_text_in_place(tree) == [(6, "run"), (17, "load")]


if __name__ == "__main__":
    import pytest

    pytest.main([__file__])
