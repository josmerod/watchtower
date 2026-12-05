"""Importing ``src`` must leave no ``data/`` and no ``logs/`` behind (T-207).

Until T-207 the ``Settings`` object made ``data/``, ``logs/`` and the log folder as soon as the configuration
loaded, and every module that asks for a logger at import (81 of them) did it again: ``import src.etl.<anything>``
from a fresh checkout wrote two directories into it. The folders now appear with the first write, and nothing else.

Every scenario runs in a subprocess: the import cache of the test session would hide the effect, and the session
has its log file somewhere else (``Tests/conftest.py``), which is not the environment of a plain run. A subprocess
gets the environment of a plain run plus ``WATCHTOWER_PROJECT_ROOT=<tmp_path>`` and its working directory inside
that ``tmp_path``, so no ``.env`` of the checkout is read either.

The variable is all a subprocess needs. Until T-323 only ``Settings`` followed it: the file-system manager and the
dashboard found the checkout from the location of their own file, and this test pointed them at the temporary root
by hand before anything was imported. The three resolve the root through one lookup now (``find_project_root``),
so nothing is patched here, and the dashboard scenario asserts that its data and config paths are under the root.
A subprocess can therefore neither read nor write the checkout's ``data/``, which in a developer's clone is the
real one; the checkout's ``data/`` and ``logs/`` are listed before and after each subprocess all the same.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
MARK = "@@import-side-effects@@"
TIMEOUT_SECONDS = 300

# What a plain run imports. The five ETLs come from five subpackages and are all in the ETL cycle; two of them
# (arxiv, humblebundles) go through BaseETL, the rest are plain modules.
PLAIN_MODULES = (
    "src.config.settings",
    "src.utils.logging",
    "src.utils.file_system",
    "src.etl.base",
    "src.etl.circuit_breaker",
    "src.etl.run_summary",
    "src.alerts.rules_store",
    "src.alerts.file_lock",
    "src.services.data_loader",
    "src.watchers.data_freshness_watcher",
    "src.api.main",
    "src.etl.news.news_get_changelog",
    "src.etl.arxiv.arxiv_etl",
    "src.etl.games.games_get_humblebundles",
    "src.etl.benchmarks.bridgebench_etl",
    "src.etl.github.stack_releases_etl",
    "src.etl.price_watch.price_watch_etl",
    "src.etl.security.security_feeds_etl",
)

# The code of the subprocess. Its arguments: the temporary root, the scenario, the checkout, then the modules.
CHILD = r'''
import importlib
import json
import logging
import sys
from pathlib import Path

root, scenario, checkout = Path(sys.argv[1]).resolve(), sys.argv[2], Path(sys.argv[3]).resolve()
assert Path.cwd().resolve().is_relative_to(root), Path.cwd()
sys.path.insert(0, str(checkout))


def listing():
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))


def report(stage, **more):
    print("@@import-side-effects@@" + json.dumps({"stage": stage, "listing": listing(), **more}), flush=True)


import src.utils.file_system as file_system

assert Path(file_system.get_project_root()) == root, file_system.get_project_root()  # the variable, and nothing else (T-323)

if scenario == "dashboard":
    import src.web.dashboard.utils as dashboard_utils

    assert Path(dashboard_utils.get_data_path("probe.json")) == root / "data" / "probe.json"
    assert Path(dashboard_utils.get_config_path("probe.json")) == root / "config" / "probe.json"

if scenario == "blocked":
    # A file where the log folder should be made: the folder cannot be created until the file is gone.
    (root / "logs").write_text("a file where the log folder should be", encoding="utf-8")

for name in sys.argv[4:]:
    importlib.import_module(name)

import src.utils.logging

logger = src.utils.logging.get_logger("import-side-effects")
report("imported")

if scenario in ("write", "dashboard"):
    logger.warning("one record")
    source = Path.cwd() / "source.json"
    source.write_text('{"copied": true}', encoding="utf-8")
    file_system.FileSystemManager().copy_file(source, "data/probe/copied.json")  # no root given: the lookup finds it
    report("written")

if scenario == "blocked":
    logger.warning("first record, folder blocked")
    blocked = listing()
    (root / "logs").unlink()
    logger.warning("second record, folder free")
    written = (root / "logs" / "watchtower.log").read_text(encoding="utf-8")
    report("blocked", blocked=blocked, first_in_file="first record" in written, second_in_file="second record" in written)
'''


def _checkout_state() -> tuple[tuple[bool, bool], frozenset[str]]:
    """Whether ``data/`` and ``logs/`` of the checkout exist, and every file and folder inside them (to depth 5)."""
    found: set[str] = set()
    exists = []
    for name in ("data", "logs"):
        base = CHECKOUT / name
        exists.append(base.is_dir())
        if not base.is_dir():
            continue
        for folder, dirs, files in os.walk(base):
            here = Path(folder)
            if len(here.relative_to(base).parts) >= 5:
                dirs[:] = []
            found.update(f"{name}/{(here / entry).relative_to(base).as_posix()}" for entry in dirs + files)
    return (exists[0], exists[1]), frozenset(found)


def _run(tmp_path: Path, scenario: str, modules: tuple[str, ...] | list[str]) -> tuple[list[dict], str, str, str]:
    """Run the scenario in a subprocess: its reports, what the imports printed, what came after them, and stderr."""
    root = tmp_path / "root"
    (root / "cwd").mkdir(parents=True)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WATCHTOWER_")}
    environment["WATCHTOWER_PROJECT_ROOT"] = str(root)
    process = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", CHILD, str(root), scenario, str(CHECKOUT), *modules],
        cwd=root / "cwd",
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT_SECONDS,
    )
    assert process.returncode == 0, f"the subprocess ended with {process.returncode}\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    lines = process.stdout.splitlines()
    first = next((index for index, line in enumerate(lines) if line.startswith(MARK)), None)
    assert first is not None, f"no report from the subprocess\nstdout:\n{process.stdout}\nstderr:\n{process.stderr}"
    reports = [json.loads(line[len(MARK) :]) for line in lines[first:] if line.startswith(MARK)]
    during_import = "\n".join(lines[:first])
    after_import = "\n".join(line for line in lines[first:] if not line.startswith(MARK))
    return reports, during_import, after_import, process.stderr


def test_importing_leaves_no_data_and_no_logs(tmp_path: Path):
    """The modules of a plain run create nothing; the first record and the first data write create their folders."""
    before = _checkout_state()

    reports, during_import, after_import, stderr = _run(tmp_path, "write", PLAIN_MODULES)

    by_stage = {report["stage"]: report for report in reports}
    assert by_stage["imported"]["listing"] == ["cwd"], "importing created something under the project root"
    assert during_import == "", f"importing printed to stdout:\n{during_import}"
    assert stderr == "", f"the subprocess wrote to stderr:\n{stderr}"

    written = by_stage["written"]["listing"]
    assert "logs" in written and "logs/watchtower.log" in written, written  # the file handler made its folder with the record
    assert "data" in written and "data/probe" in written and "data/probe/copied.json" in written, written  # the writer of file_system.py made the parent
    assert "one record" in (tmp_path / "root" / "logs" / "watchtower.log").read_text(encoding="utf-8")
    assert "one record" in after_import, after_import  # and the console handler printed it as before

    assert _checkout_state() == before, "the checkout's data/ or logs/ changed"


def test_dashboard_app_import(tmp_path: Path):
    """Importing the dashboard app creates nothing, writes no record and prints nothing (T-322).

    Until T-322 the import left ten records in an empty root: the layout, built at import, read the shortcuts of
    the palette and ``changelog.json``; ``videos_tab`` and ``courses_tab`` loaded their data; and Notifications
    logged its own registration. The palette and the changelog are read with each page now, the two tabs load
    on their first render, and ``logs/`` appears with the first record of the first request — which is the T-207
    rule: the folder comes with a write. The test pins both ends, so that an import that starts leaving anything
    is caught.
    """
    before = _checkout_state()

    reports, during_import, _after_import, _stderr = _run(tmp_path, "dashboard", ["src.web.dashboard.app"])

    by_stage = {report["stage"]: report for report in reports}
    listing = by_stage["imported"]["listing"]
    assert listing == ["cwd"], f"importing the dashboard app created: {listing}"
    assert during_import == "", f"importing printed to stdout:\n{during_import}"

    written = by_stage["written"]["listing"]
    assert written == ["cwd", "cwd/source.json", "data", "data/probe", "data/probe/copied.json", "logs", "logs/watchtower.log"], written
    assert "one record" in (tmp_path / "root" / "logs" / "watchtower.log").read_text(encoding="utf-8")

    assert _checkout_state() == before, "the checkout's data/ or logs/ changed"


def test_log_folder_that_cannot_be_made(tmp_path: Path):
    """A folder that cannot be made fails the way a file that cannot be opened fails.

    Configuring logging raises nothing. The record that needed the file is reported on stderr by ``handleError``,
    the console handler still prints it, and the next record tries the folder again.
    """
    before = _checkout_state()

    reports, _during_import, after_import, stderr = _run(tmp_path, "blocked", ["src.utils.logging"])

    by_stage = {report["stage"]: report for report in reports}
    assert by_stage["imported"]["listing"] == ["cwd", "logs"]  # the file that stands where the folder should be
    assert by_stage["blocked"]["blocked"] == ["cwd", "logs"], "something was created although the folder could not be"
    assert "first record, folder blocked" in after_import and "second record, folder free" in after_import, after_import  # the console handler kept working
    assert "--- Logging error ---" in stderr, f"handleError did not report the failed folder:\n{stderr}"
    assert not by_stage["blocked"]["first_in_file"] and by_stage["blocked"]["second_in_file"]
    assert by_stage["blocked"]["listing"] == ["cwd", "logs", "logs/watchtower.log"]

    assert _checkout_state() == before, "the checkout's data/ or logs/ changed"


# --- the static guard: no module of src/ writes at import ---

WRITES_AT_IMPORT = {
    "mkdir": "a folder is made",
    "makedirs": "a folder is made",
    "ensure_directory": "a folder is made",
    "ensure_directories": "a folder is made",
    "write_text": "a file is written",
    "write_bytes": "a file is written",
    "to_csv": "a file is written",
    "to_json": "a file is written",
    "to_parquet": "a file is written",
    "copy2": "a file is written",
    "copyfile": "a file is written",
    "copytree": "files are written",
    "move": "files are written",
    "FileHandler": "a log file is opened",
    "RotatingFileHandler": "a log file is opened",
    "TimedRotatingFileHandler": "a log file is opened",
}
WRITE_MODES = {"w", "a", "x", "wb", "ab", "xb", "w+", "a+"}


def _mode(call: ast.Call) -> str:
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
        return str(call.args[1].value)
    for keyword in call.keywords:
        if keyword.arg == "mode" and isinstance(keyword.value, ast.Constant):
            return str(keyword.value.value)
    return "r"


def _is_main_guard(test: ast.AST) -> bool:
    """Whether a module-level ``if`` is ``if __name__ == "__main__":``, which runs only when the file is executed."""
    return isinstance(test, ast.Compare) and any(isinstance(value, ast.Constant) and value.value == "__main__" for value in test.comparators)


def _writes(statement: ast.AST) -> list[tuple[int, str]]:
    """The writes of one module-level statement: (line, what)."""
    found = []
    for node in ast.walk(statement):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Attribute):
            name = function.attr
        elif isinstance(function, ast.Name):
            name = function.id
        else:
            continue
        if name == "open":
            if _mode(node) in WRITE_MODES:
                found.append((node.lineno, "a file is opened for writing"))
        elif name in WRITES_AT_IMPORT:
            found.append((node.lineno, WRITES_AT_IMPORT[name]))
    return found


_COMPOUND = (ast.If, ast.Try, ast.With, ast.For, ast.While)


def _module_level_statements(body: list[ast.stmt]):
    """The statements that run when the module is imported: not inside a function, not behind the ``__main__`` guard.

    A compound statement is not walked as a whole (that would reach the functions defined inside it): only its
    header runs at import, as in ``with open(path, "w")`` or ``if ensure_directories([]):``, and so do the
    module-level statements of its branches.
    """
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(statement, ast.ClassDef):
            yield from _module_level_statements(statement.body)
        elif isinstance(statement, _COMPOUND):
            if isinstance(statement, ast.If) and _is_main_guard(statement.test):
                continue
            headers = [getattr(statement, name, None) for name in ("test", "iter", "subject")]
            headers += [item.context_expr for item in getattr(statement, "items", [])]
            yield from (header for header in headers if header is not None)
            for part in (statement.body, getattr(statement, "orelse", []), getattr(statement, "finalbody", [])):
                yield from _module_level_statements(part)
            for handler in getattr(statement, "handlers", []):
                yield from _module_level_statements(handler.body)
        else:
            yield statement


def test_no_module_of_src_writes_at_import():
    """Nothing under ``src/`` makes a folder, writes a file or opens a log file while it is imported.

    The subprocesses above import a sample; this reads every module. The bundled miner is read like the rest since
    T-322: its ``logger.py`` used to make ``logs/`` and open its two files at import, and nothing else writes there.
    """
    offenders = []
    for path in sorted((CHECKOUT / "src").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for statement in _module_level_statements(tree.body):
            for line, what in _writes(statement):
                offenders.append(f"{path.relative_to(CHECKOUT).as_posix()}:{line}: {what} at import (T-207)")

    assert not offenders, "\n".join(offenders)


if __name__ == "__main__":
    pytest.main([__file__])
