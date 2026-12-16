"""No ETL writes a CSV copy of its data (T-379, 2026-12-16).

Until then 39 ETL modules of ``src`` wrote a CSV next to their JSON, cycle after cycle: 628 files, 705.9 MB, in production on
2026-12-16, and no reader opened one. The only read of a CSV outside the ETLs is the branch by suffix of
``src/repositories/base_repository.py``, which no repository uses, and the dashboard and the API load every file by an exact
path, all of them a JSON. A CSV a module reads is its source, a download of the site, and those stay (one of them by the name of its download); so does the
raw capture of LiveBench, kept on purpose as the provenance of its scores.

This file reads every module of ``src/etl`` as an AST and fails on what writes a CSV: a call to ``to_csv``, ``csv.writer``,
``csv.DictWriter``, ``writerow`` or ``writerows``, or a name of a file that ends in ``.csv``. What may stay is in ``ALLOWED``
with its reason; a row whose writer is gone fails too. ``DataFrameETL`` keeps a default ``load`` that writes a CSV, and no module
of ``src`` subclasses it: the last test holds it so.

The module of T-384 is skipped by name and never opened. A failure says the path and the line, never the text of the line.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
NOT_WALKED = "etl/news/news_get_gooddevs.py"  # the user's row T-384: it keeps its own copy, and is never opened
ETL = CHECKOUT / "src" / "etl"
WRITES = {"to_csv", "writerow", "writerows"}
MAKES_A_WRITER = {"writer", "DictWriter"}

# module -> why its CSV may stay
ALLOWED = {
    "etl/base.py": "DataFrameETL, a base class no module of src subclasses: its default load and save_as_csv write a CSV",
    "etl/benchmarks/livebench_etl.py": "the raw scores captured from the page load (RAW_CSV_NAME), kept on purpose as the provenance of the JSON",
    "etl/skills_mcp/linkly_etl.py": "the addresses of the two CSV downloads of the ranking, which it reads with csv.DictReader and turns into JSON",
}


def _ends_in_csv(node: ast.AST) -> bool:
    """Whether a string of the tree, or the tail of an f-string, is the name of a CSV file."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.endswith(".csv")
    return isinstance(node, ast.JoinedStr) and bool(node.values) and _ends_in_csv(node.values[-1])


def writers(tree: ast.AST) -> list[int]:
    """The lines where the tree writes a CSV."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            makes_one = node.func.attr in MAKES_A_WRITER and isinstance(node.func.value, ast.Name) and node.func.value.id == "csv"
            if node.func.attr in WRITES or makes_one:
                lines.add(node.lineno)
        elif _ends_in_csv(node):
            lines.add(node.lineno)
    return sorted(lines)


@pytest.mark.parametrize("code", ["df.to_csv(path)", "w = csv.DictWriter(f, fieldnames=names)", "w = csv.writer(f)", "w.writerow(row)", "w.writerows(rows)", 'path = "items.csv"', 'path = f"{stem}.csv"'])
def test_the_walk_sees_every_way_of_writing_a_csv(code: str) -> None:
    assert writers(ast.parse(code)) == [1]


def test_the_walk_ignores_a_csv_that_is_read() -> None:
    assert writers(ast.parse('rows = list(csv.DictReader(f)); df = pd.read_csv(url); kind = "text/csv"')) == []


def census() -> dict[str, list[int]]:
    """The lines that write a CSV, by module of ``src/etl``, and the number of modules read."""
    read = []
    for path in sorted(ETL.rglob("*.py")):
        if "__pycache__" not in path.parts and path.relative_to(CHECKOUT / "src").as_posix() != NOT_WALKED:  # left out by name, before it is opened
            read.append((path.relative_to(CHECKOUT / "src").as_posix(), path.read_text(encoding="utf-8")))
    return len(read), {module: lines for module, text in read if (lines := writers(ast.parse(text)))}


def test_no_etl_writes_a_csv_copy() -> None:
    """One that is not on the list was written since the wave: nothing under ``data/`` reads a CSV, so the copy has no reader."""
    read, found = census()
    assert read >= 200  # the whole package was read: 207 modules on 2026-12-15
    assert {module: lines for module, lines in found.items() if module not in ALLOWED} == {}


def test_a_row_of_the_list_names_a_writer_that_is_still_there() -> None:
    """A row whose writer was removed goes: the list says what the code does today."""
    assert ALLOWED.keys() - census()[1].keys() == set()


def test_no_module_of_src_subclasses_the_dataframe_etl() -> None:
    """Its default ``load`` writes a CSV nobody reads (T-379): an ETL built on it would bring the copies back."""
    subclasses = []
    for path in sorted((CHECKOUT / "src").rglob("*.py")):
        relative = path.relative_to(CHECKOUT / "src").as_posix()
        if "__pycache__" in path.parts or relative in {NOT_WALKED, "etl/base.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ClassDef) and any(isinstance(base, (ast.Name, ast.Attribute)) and getattr(base, "id", getattr(base, "attr", "")) == "DataFrameETL" for base in node.bases):
                subclasses.append(f"{relative}:{node.lineno}")
    assert subclasses == []
