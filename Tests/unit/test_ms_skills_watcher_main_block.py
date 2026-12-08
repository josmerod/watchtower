"""The standalone run of the Microsoft skills watcher: the result as JSON on stdout, and every other line through the logger
of the module (T-474).

The block printed to stdout and to stderr, one of its lines built with the exception as it was, printed a traceback, and
wrote a path by hand. It is read as source, as Tests/web/dashboard/test_three_prints.py reads the blocks of the dashboard,
and it is driven through ``main()`` with a double in place of the class: nothing here builds the real watcher, which would
make the folders of the watcher under the project and launch a browser.

Who runs the watcher: ``run_watcher.py``, which imports the class and calls ``run()``. The block runs only by hand, and
nothing in the tree reads what it writes on stdout.
"""

import ast
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.watchers import ms_skills_watcher
from Tests.unit.ms_skills_watcher_support import HOST, KEY, page_refused

MODULE_LOGGER = ms_skills_watcher.logger.name  # read off the module, which takes its logger at import; never typed (T-491)

# How the line of the standalone run names the dump: its path from the root of the project.
DUMP = "data/watchers/ms_applied_skills/events/debug/ms_skills_page_failed.html"


def _tree() -> ast.Module:
    """The tree of the module."""
    return ast.parse(Path(ms_skills_watcher.__file__).read_text(encoding="utf-8"))


def _standalone_block(tree: ast.Module) -> ast.Module:
    """The ``if __name__ == "__main__":`` block of ``tree``, as a module of its own: what runs when the watcher is started alone."""
    (guard,) = [node for node in tree.body if isinstance(node, ast.If) and isinstance(node.test, ast.Compare) and any(isinstance(value, ast.Constant) and value.value == "__main__" for value in node.test.comparators)]
    return ast.Module(body=guard.body, type_ignores=[])


def _of_the_standalone_run(tree: ast.Module) -> list[ast.stmt]:
    """The statements of the block, and those of the function of the module it calls when it calls one."""
    statements = list(_standalone_block(tree).body)
    for node in _standalone_block(tree).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
            for function in tree.body:
                if isinstance(function, ast.FunctionDef) and function.name == node.value.func.id:
                    statements += list(function.body)
    return statements


def _calls(statements: list[ast.stmt], names: tuple[str, ...]) -> list[ast.Call]:
    """The calls under ``statements`` whose function starts with one of ``names``."""
    return [node for statement in statements for node in ast.walk(statement) if isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[0] in names]


def test_the_standalone_run_prints_the_result_alone_and_writes_no_path_by_hand() -> None:
    """One ``print`` under the block, the one that writes the result to stdout; no traceback; no path written by hand."""
    statements = _of_the_standalone_run(_tree())

    prints = [ast.unparse(node) for node in _calls(statements, ("print",))]
    assert prints == ["print(json.dumps(result, indent=2, ensure_ascii=False))"], prints
    assert [ast.unparse(node) for node in _calls(statements, ("traceback",))] == []
    written = "\n".join(ast.unparse(statement) for statement in statements)
    assert "data/watchers" not in written, written


def test_the_module_takes_its_logger_at_import_and_the_standalone_run_speaks_through_it() -> None:
    """The logger of the module at import, by one literal, and that literal is the name the logger got; that the name is the path of
    the module, since it has an entry point, Tests/unit/test_etl_logger_names.py holds. The block says everything else through it,
    the error through ``error_text`` and its frames, and never with ``exc_info``."""
    tree = _tree()
    taken_at_import = [ast.unparse(node) for node in tree.body if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "logger" for target in node.targets)]
    assert taken_at_import == [f"logger = get_logger('{MODULE_LOGGER}')"], taken_at_import

    calls = _calls(_of_the_standalone_run(tree), ("logger", "logging", "print", "traceback"))
    said = [(ast.unparse(node.func), ast.unparse(node.args[0])) for node in calls if node.args and ast.unparse(node.func).startswith("logger.")]
    assert said and all(func in {"logger.info", "logger.error"} for func, _ in said), said
    assert not [node for node in calls if ast.unparse(node.func).startswith("logging.")], "a logger configured by hand"
    assert not [keyword.arg for node in calls for keyword in node.keywords if keyword.arg == "exc_info"]
    (error,) = [argument for func, argument in said if func == "logger.error"]
    assert error == "f'Error running watcher: {error_text(e)}\\n{error_frames(e)}'", error


@pytest.fixture
def standalone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The watcher the standalone run builds, in place of the class: it answers what a test gives, and nothing is launched."""
    fake = SimpleNamespace(
        extract_value=lambda: {"skills_count": 2, "skills": [], "extraction_method": "playwright_dynamic_paginated"},
        project_root=tmp_path,
        events_dir=tmp_path / "data" / "watchers" / "ms_applied_skills" / "events",
    )
    monkeypatch.setattr(ms_skills_watcher, "MSAppliedSkillsWatcher", lambda: fake)
    return fake


def _lines(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """What the logger of the module said: level and message."""
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == MODULE_LOGGER]


def _run(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> tuple[str, str, list[tuple[int, str]]]:
    """The standalone run once: what it wrote on stdout, on stderr, and what its logger said."""
    caplog.set_level(logging.DEBUG, logger=MODULE_LOGGER)
    assert callable(getattr(ms_skills_watcher, "main", None)), "the module has no main(): the block runs only by its own hand"
    ms_skills_watcher.main()
    out, err = capsys.readouterr()
    return out, err, _lines(caplog)


def test_a_run_that_reads_the_catalog_prints_the_json_alone(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], standalone: SimpleNamespace) -> None:
    """The result goes to stdout as JSON and nothing else does; the summary goes through the logger at INFO."""
    out, err, lines = _run(caplog, capsys)

    result = {"skills_count": 2, "skills": [], "extraction_method": "playwright_dynamic_paginated"}
    assert out == json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    assert err == ""
    assert lines == [(logging.INFO, "Running MS Skills Watcher once..."), (logging.INFO, "Extraction completed!"), (logging.INFO, "Found 2 Applied Skills")]


def test_an_error_of_the_run_says_its_class_and_its_frames(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], standalone: SimpleNamespace) -> None:
    """The run raises, with an error whose message repeats the whole address: the line says the class and the frames alone."""
    failure = page_refused("Page.goto")

    def raises() -> dict[str, Any]:
        raise failure

    standalone.extract_value = raises
    out, err, lines = _run(caplog, capsys)

    assert out == "" and err == ""
    assert lines[0] == (logging.INFO, "Running MS Skills Watcher once...")
    ((level, text),) = lines[1:]
    assert level == logging.ERROR
    assert text.split("\n")[0] == "Error running watcher: RuntimeError"
    assert HOST not in text and KEY not in text, text
    assert "Traceback (most recent call last):" in text


def test_a_result_that_carries_an_error_names_it_and_the_dump_when_there_is_one(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], standalone: SimpleNamespace) -> None:
    """The result carries the class of an error, and the HTML of the failed page is where the watcher keeps it: both are said at INFO,
    the file by its path from the root of the project."""
    standalone.extract_value = lambda: {"skills_count": 0, "skills": [], "error": "RuntimeError"}
    dump = standalone.events_dir / "debug" / "ms_skills_page_failed.html"
    dump.parent.mkdir(parents=True)
    dump.write_text("<html><body>Made up: the page that failed.</body></html>", encoding="utf-8")

    out, err, lines = _run(caplog, capsys)

    assert json.loads(out) == {"skills_count": 0, "skills": [], "error": "RuntimeError"}
    assert err == ""
    assert lines == [
        (logging.INFO, "Running MS Skills Watcher once..."),
        (logging.INFO, "Extraction completed!"),
        (logging.INFO, "Found 0 Applied Skills"),
        (logging.INFO, "Error occurred: RuntimeError"),
        (logging.INFO, f"The HTML of the failed page is in {DUMP}"),
    ]


def test_a_result_without_an_error_names_no_dump(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], standalone: SimpleNamespace) -> None:
    """A run whose result carries no error says nothing of a dump, be there one in the folder or not."""
    dump = standalone.events_dir / "debug" / "ms_skills_page_failed.html"
    dump.parent.mkdir(parents=True)
    dump.write_text("<html><body>Made up: the dump of an older failure.</body></html>", encoding="utf-8")

    out, err, lines = _run(caplog, capsys)

    assert json.loads(out)["skills_count"] == 2 and err == ""
    assert [text for _, text in lines if "failed page" in text] == []
