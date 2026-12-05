"""No class built on ``BaseETL`` defines its own ``run``: the base's ``run()`` is the one pipeline (T-359).

From its first commit (2025-05-31) until T-359, ``ADHDPublicationETL`` overrode ``run()`` with a thin pipeline that
caught every exception and only logged it. In production a failing run exited 0 (the orchestrator printed SUCCESS),
and the ETL had no row in ``data/metrics/etl_runs_latest.json``, no retries, no empty-run accounting (T-214) and no
circuit breaker: every other ETL of the family had a row after a cycle, and this one did not.

A subclass gets all of that from ``BaseETL.run()`` or gets none of it, and nothing else notices which. So the sources
under ``src/`` are read here, not imported, and the guard fails at the next override, whether in a direct subclass or
in one behind an intermediate base (``SimpleETL``, ``DataFrameETL``, ``PortalAidETL``).
"""

import ast
from collections.abc import Mapping
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
ROOT = "BaseETL"


def _base_names(node: ast.ClassDef) -> set[str]:
    """The names a class is written on: ``BaseETL``, ``BaseETL[dict, Model]`` and ``base.BaseETL`` all give ``BaseETL``."""
    names = set()
    for base in node.bases:
        while isinstance(base, ast.Subscript):
            base = base.value
        if isinstance(base, ast.Name):
            names.add(base.id)
        elif isinstance(base, ast.Attribute):
            names.add(base.attr)
    return names


def _defines_run(node: ast.ClassDef) -> bool:
    return any(isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef) and statement.name == "run" for statement in node.body)


def base_etl_family(sources: Mapping[str, str]) -> set[str]:
    """The names of the classes under ``sources`` that are built on ``BaseETL``, directly or through other classes of ``sources``.

    ``sources`` maps the path of a file to its source. Bases are resolved by name among the classes of ``sources``,
    so a base imported under another name (``from src.etl.base import BaseETL as ETL``) is not followed.
    """
    bases_of: dict[str, set[str]] = {}
    for source in sources.values():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef):
                bases_of.setdefault(node.name, set()).update(_base_names(node))

    family = {ROOT}
    while True:
        grown = family | {name for name, bases in bases_of.items() if bases & family}
        if grown == family:
            return family
        family = grown


def run_overrides(sources: Mapping[str, str]) -> list[tuple[str, str]]:
    """The classes under ``sources`` built on ``BaseETL`` that define a ``run`` of their own, as ``(path, class name)``.

    ``BaseETL`` itself is the one allowed to: its ``run()`` is the pipeline every other one must use.
    """
    family = base_etl_family(sources) - {ROOT}
    return sorted((path, node.name) for path, source in sources.items() for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ClassDef) and node.name in family and _defines_run(node))


# The override of T-359 as it stood in ``src/etl/adhd/adhd_publications_etl.py`` until then, in its class; the other
# methods of the class are left out, as the walker reads the class and its ``run`` alone.
OLD_OVERRIDE = """class ADHDPublicationETL(BaseETL):
    def run(self):
        self.logger.info(f"Starting ETL pipeline: {self.name}")
        try:
            extracted_data = self.extract()
            if not extracted_data:
                self.logger.warning("Extraction yielded no data. Skipping transform and load.")
                return

            transformed_data = self.transform(extracted_data)
            if not transformed_data:
                self.logger.warning("Transformation yielded no data. Skipping load.")
                return

            self.load(transformed_data)
            self.logger.info(f"ETL pipeline: {self.name} completed successfully.")
        except Exception as e:
            self.logger.error(f"Error during ETL pipeline: {self.name}: {e}", exc_info=True)
            # Depending on desired behavior, you might re-raise or handle specific exceptions differently
            # For now, just logging and exiting the run method
"""


def test_no_class_built_on_base_etl_defines_its_own_run() -> None:
    sources = {path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8") for path in sorted(SRC.rglob("*.py"))}

    assert "ADHDPublicationETL" in base_etl_family(sources)  # the family is found; a walker that resolved nothing would never fail
    overrides = run_overrides(sources)

    assert not overrides, (
        "a class built on BaseETL defines its own run(): "
        + ", ".join(f"{path} ({name})" for path, name in overrides)
        + ". Delete it: BaseETL.run() is the pipeline, with the retries, the empty-run accounting (T-214), the circuit breaker and the run summary; a subclass implements extract, transform and load (T-359)."
    )


def test_the_walker_reports_the_override_it_was_written_for() -> None:
    """The guard sees what it is after, the override of T-359 alone and behind an intermediate base, and nothing else."""
    sources = {
        "etl/base.py": "class BaseETL(ABC, Generic[InputType, OutputType]):\n    def run(self):\n        pass\n\nclass SimpleETL(BaseETL[dict, dict]):\n    pass\n",
        "etl/adhd/adhd_publications_etl.py": OLD_OVERRIDE,
        "etl/spanish_public_aid/_portal_base.py": "class PortalAidETL(BaseETL[dict[str, Any], PortalAidModel]):\n    pass\n",
        "etl/spanish_public_aid/godella_ayudas_etl.py": "class GodellaAyudasETL(PortalAidETL):\n    def run(self):\n        pass\n",
        "etl/news/valencia_events_etl.py": "class ValenciaEventsETL(base.BaseETL[dict, ValenciaEvent]):\n    def load(self, data):\n        pass\n",
        "etl/fourchan/fourchan_generals_etl.py": "class FourChanGeneralsETL(SimpleETL):\n    def load(self, data):\n        pass\n",
        "watchers/base_watcher.py": "class BaseWatcher:\n    def run(self):\n        pass\n",
    }

    assert base_etl_family(sources) == {"BaseETL", "SimpleETL", "FourChanGeneralsETL", "ADHDPublicationETL", "PortalAidETL", "GodellaAyudasETL", "ValenciaEventsETL"}
    assert run_overrides(sources) == [
        ("etl/adhd/adhd_publications_etl.py", "ADHDPublicationETL"),
        ("etl/spanish_public_aid/godella_ayudas_etl.py", "GodellaAyudasETL"),
    ]
