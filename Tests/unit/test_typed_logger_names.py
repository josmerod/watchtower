"""No test names a logger by a name typed by hand (T-491).

A logger of ``src`` is named by the path of its module, and the wave that renames loggers leaves a test that typed the old name
mute: it asks ``caplog`` for the lines of a logger nobody writes under any more, reads none, and passes. The four tests of T-439
asked for the lines of ``DataFreshnessWatcher``; the next wave named that logger by its path (T-474), and the four read no line
and passed just the same, until ``5f270081`` made them read the name off the module.

Here every file under ``Tests/`` is read as a tree. A string handed over as the name of a logger fails: in ``logging.getLogger()``
and in the ``logger`` of ``caplog.at_level()`` and ``caplog.set_level()``, typed there or kept in a name the file fills with one
string, which is how the four tests kept it. ``ALLOWED`` holds the names a test writes on purpose, each with its reason: the loggers of a
library (urllib3), the loggers a test builds and hands to the object under test, and two names of ``src`` that have to exist before the
object that keeps them is built (each pinned by a test that reads the source). An entry that no test types any more fails too.

The other way is to read the name where the module keeps it: ``module.logger.name``, or the logger of the object under test.
"""

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# (the file, the name): why a test types it on purpose.
ALLOWED: dict[tuple[str, str], str] = {
    # Loggers of a library: the project does not name them, so no wave renames them.
    ("Tests/etl/test_abtorrents_etl.py", "urllib3"): "the logger of urllib3: put at DEBUG, as a DEBUG run of the cycle would, and read after the run",
    ("Tests/etl/test_games_get_ggdeals_bundles.py", "urllib3"): "the logger of urllib3: put at DEBUG, as a DEBUG run of the cycle would",
    ("Tests/etl/test_proxy_manager.py", "urllib3.connectionpool"): "a logger of urllib3: the filter of the manager drops some of its lines, and the tests read which are left",
    ("Tests/etl/test_proxy_manager.py", "urllib3.util.retry"): "a logger of urllib3, read the same way as the pool",
    # Two names of ``src`` that have to exist before the object that keeps them is built: each is pinned by a test that reads the source.
    ("Tests/unit/ms_skills_watcher_support.py", "Watcher_ms_applied_skills"): "the name the base gives the logger of the Microsoft skills watcher; the autouse fixture and the readers need it before any watcher is built, and the ``watcher`` fixture fails every test that reads a line if the two part ways",
    ("Tests/unit/test_backup_utils_log_types.py", "watchtower.__main__"): "the name the standalone block of ``backup_utils`` gives its logger; a test of the file reads the block as a tree and fails if the name changes",
    # Loggers a test builds and hands to the object under test, which writes through the logger it is given: ``src`` never names them.
    ("Tests/etl/test_arxiv_etl.py", "test.arxiv_etl"): "built for an ETL the test builds by hand; caplog is asked about it by the same name",
    ("Tests/etl/test_garden_plain_text.py", "garden-plain-text-test"): "built for an ETL the test builds by hand",
    ("Tests/etl/test_news_feed.py", "news_feed.test.kept"): "built for the helper, which writes through the logger it is given",
    ("Tests/etl/test_openalex_etl.py", "openalex-key-test"): "built for an ETL the test builds by hand; caplog is asked about it by the same name",
    ("Tests/etl/test_valencia_events_composer.py", "valencia_events.test.wrapper"): "the logger of a double of an ETL whose run fails: the line of the wrapper is what the test reads",
    ("Tests/etl/test_valencia_events_geocode.py", "test"): "built for each ``Geocoder`` the test constructs",
    ("Tests/etl/test_valencia_events_pages.py", "valencia_events.test.pages"): "built for the reader of the event pages: the logger it takes by default configures the root logger, which drops the handler of caplog",
    ("Tests/etl/test_valencia_events_sources.py", "valencia_events.test.featured"): "built by the test and given to the function under test",
    ("Tests/etl/test_valencia_events_sources.py", "valencia_events.test.visitvalencia"): "built by the test and given to the function under test",
    ("Tests/etl/test_valencia_events_sources.py", "valencia_events.test.no_cards"): "built by the test and given to the function under test",
    ("Tests/unit/test_feed_fetch.py", "feed-fetch-test"): "built for the helper, which writes through the logger it is given",
    ("Tests/unit/test_handle_exception.py", "tests.handle_exception"): "a plain logger of the test: no handler of the project writes a file",
    ("Tests/unit/test_run_summary.py", "test.run_summary"): "built for the function under test, which writes through the logger it is given",
    ("Tests/unit/test_zone_names.py", "test.zone.one"): "built for the helper: two loggers tell whether a warning is said once per logger",
    ("Tests/unit/test_zone_names.py", "test.zone.two"): "built for the helper: the second of the two",
    ("Tests/unit/test_zone_names.py", "test.zone.silent"): "built for the helper: a text that ends in no zone name says nothing",
    ("Tests/web/dashboard/test_callback_refused.py", "refused-callback-test"): "built to drop what Flask says about a handled error",
}

SAYS = "is typed by hand. Read it off the module under test (module.logger.name), or allow it here with its reason"


def _string_constants(tree: ast.AST) -> dict[str, str]:
    """Every name the file fills with one string, wherever it is, with the first string it is given."""
    constants: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            for target in targets:
                if isinstance(target, ast.Name) and target.id not in constants:
                    constants[target.id] = value.value
    return constants


def typed_names(source: str, path: str) -> list[tuple[str, str]]:
    """Every string the file hands over as the name of a logger: ``(path:line, name)``, in the order of the file.

    A name read off a module, a call, or anything but a string is not typed: nothing says where it comes from.
    """
    tree = ast.parse(source)
    constants = _string_constants(tree)
    found: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if (isinstance(function, ast.Attribute) and function.attr == "getLogger") or (isinstance(function, ast.Name) and function.id == "getLogger"):
            asked = node.args[:1] + [keyword.value for keyword in node.keywords if keyword.arg == "name"]
        elif isinstance(function, ast.Attribute) and function.attr in {"at_level", "set_level"} and isinstance(function.value, ast.Name) and function.value.id == "caplog":
            asked = node.args[1:2] + [keyword.value for keyword in node.keywords if keyword.arg == "logger"]
        else:
            continue
        for given in asked:
            if isinstance(given, ast.Constant) and isinstance(given.value, str):
                found.append((f"{path}:{given.lineno}", given.value))
            elif isinstance(given, ast.Name) and given.id in constants:
                found.append((f"{path}:{given.lineno}", constants[given.id]))
    return found


def _typed_in(root: Path) -> list[tuple[str, str]]:
    """Every typed name under ``Tests/`` of a tree, file by file."""
    found: list[tuple[str, str]] = []
    for path in sorted((root / "Tests").rglob("*.py")):
        found.extend(typed_names(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()))
    return found


def _errors(typed: list[tuple[str, str]], allowed: dict[tuple[str, str], str]) -> list[str]:
    """The lines that fail: a typed name that is not allowed, then an allowed name that is typed nowhere."""
    wrong = [f"{place}: {name!r} {SAYS}" for place, name in typed if allowed.get((place.rsplit(":", 1)[0], name)) is None]
    typed_pairs = {(place.rsplit(":", 1)[0], name) for place, name in typed}
    stale = [f"{file}: {name!r} is allowed but typed nowhere: take the entry out" for file, name in sorted(allowed) if (file, name) not in typed_pairs]
    return wrong + stale


def test_no_test_names_a_logger_by_a_name_typed_by_hand() -> None:
    typed = _typed_in(REPO_ROOT)
    assert _errors(typed, ALLOWED) == [], "\n".join(_errors(typed, ALLOWED))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('with caplog.at_level(logging.WARNING, logger="src.etl.one"):\n    pass\n', ["src.etl.one"]),
        ('with caplog.set_level("DEBUG", "src.etl.two"):\n    pass\n', ["src.etl.two"]),
        ('logger = logging.getLogger("src.etl.three")\n', ["src.etl.three"]),
        ('logger = logging.getLogger(name="src.etl.four")\n', ["src.etl.four"]),
        ('NAME = "src.etl.five"\nwith caplog.at_level("INFO", logger=NAME):\n    pass\n', ["src.etl.five"]),
        ("def read(caplog):\n    name = 'src.etl.six'\n    caplog.set_level('INFO', logger=name)\n", ["src.etl.six"]),
        ('caplog.at_level("WARNING", logger="src.etl.seven")\nlogging.getLogger("src.etl.eight")\n', ["src.etl.seven", "src.etl.eight"]),
    ],
)
def test_what_the_guard_reads(source: str, expected: list[str]) -> None:
    assert [name for _, name in typed_names(source, "Tests/unit/sample.py")] == expected


@pytest.mark.parametrize(
    "source",
    [
        "with caplog.at_level(logging.WARNING, logger=watcher.logger.name):\n    pass\n",
        "with caplog.at_level(logging.WARNING, logger=_watcher_logger()):\n    pass\n",
        'name = watcher.logger.name\ncaplog.set_level("DEBUG", logger=name)\n',
        "logging.getLogger(__name__)\n",
        "logging.getLogger()\n",
        "caplog.at_level(logging.WARNING)\n",
        'source = \'logger = logging.getLogger("src.etl.typed")\'\n',
        'logging.getLogger(f"{package}.typed")\n',
        'NAME = "src.etl.one"\nother = NAME.lower()\n',
    ],
)
def test_what_the_guard_does_not_read(source: str) -> None:
    assert typed_names(source, "Tests/unit/sample.py") == []


def test_the_place_is_the_line_of_the_string() -> None:
    source = '\n\nNAME = "src.etl.here"\nwith caplog.at_level("INFO", logger=NAME):\n    pass\nwith caplog.at_level("INFO", logger="src.etl.there"):\n    pass\n'
    assert typed_names(source, "Tests/unit/sample.py") == [("Tests/unit/sample.py:4", "src.etl.here"), ("Tests/unit/sample.py:6", "src.etl.there")]


# A test double: the name the watcher gave its logger before T-474, kept in a name the file fills with one string; a logger of the
# test itself; and the same ask made the right way.
DOUBLE = "import logging\n\nfrom src.watchers import data_freshness_watcher\n\n" + 'WATCHER = "DataFreshnessWatcher"\n' + "with caplog.at_level(logging.WARNING, logger=WATCHER):\n    pass\n" + 'logging.getLogger("sample.of_the_test")\n' + "with caplog.at_level(logging.WARNING, logger=data_freshness_watcher.logger.name):\n    pass\n"


def _a_tree(tmp_path: Path, source: str, name: str = "double.py") -> None:
    folder = tmp_path / "Tests" / "unit"
    folder.mkdir(parents=True)
    (folder / name).write_text(source, encoding="utf-8")


def test_a_test_that_types_a_name_fails(tmp_path: Path) -> None:
    """RED with a test double that types a name."""
    _a_tree(tmp_path, DOUBLE)
    assert _errors(_typed_in(tmp_path), {("Tests/unit/double.py", "sample.of_the_test"): "a logger of the test itself"}) == [f"Tests/unit/double.py:6: 'DataFreshnessWatcher' {SAYS}"]


def test_the_same_double_passes_once_it_reads_the_name_off_the_module(tmp_path: Path) -> None:
    """GREEN with the guard: the typed ask is gone, and what stays is allowed with its reason."""
    _a_tree(tmp_path, DOUBLE.replace('WATCHER = "DataFreshnessWatcher"\n', "").replace("logger=WATCHER", "logger=data_freshness_watcher.logger.name"))
    assert _errors(_typed_in(tmp_path), {("Tests/unit/double.py", "sample.of_the_test"): "a logger of the test itself"}) == []


def test_an_allowed_name_that_no_test_types_is_stale(tmp_path: Path) -> None:
    _a_tree(tmp_path, 'logging.getLogger("sample.here")\n')
    assert _errors(_typed_in(tmp_path), {("Tests/unit/gone.py", "sample.gone"): "typed by a test that is gone", ("Tests/unit/double.py", "sample.here"): "a logger of the test"}) == ["Tests/unit/gone.py: 'sample.gone' is allowed but typed nowhere: take the entry out"]
