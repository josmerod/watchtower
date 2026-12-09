"""No script of the cycle logs under ``__main__`` nor through the root logger (T-388), and no module of the repository names its logger with another literal (T-472, T-497).

``run_all_etl_orchestrator.run_script`` runs every entry of ``ETL_SCRIPTS`` by its path, so in that process
``__name__`` is ``__main__``. Twenty-one scripts took their logger with ``get_logger(__name__)`` and had that one
name between them in the common log; the five wrappers of YouTube sent their lines to the root logger, which has
none. A script of the cycle names its logger with its own dotted path: ``get_logger("src.etl.<package>.<module>")``.
Since T-472 every module under ``src`` does, at any depth in the call; since T-497 every ``.py`` of the tree
outside ``Tests`` is read, ``run_backup.py`` at the root among them.

Each script is read as a syntax tree: nothing of ``src`` is imported. A tree does not say where a name comes from,
so ``get_logger`` is taken for what the scripts import from ``src.utils.logging`` and ``logging`` for the library's.
"""

import ast
import os
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import run_all_etl_orchestrator as orch

# The calls of ``logging`` and of a logger that write a record. ``setLevel``, ``addHandler`` and ``basicConfig`` tune
# one and write none.
WRITES_A_RECORD = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "fatal", "log"})

WHY = {
    "__name__": "names its logger with __name__, which is __main__ in a script run by its path",
    "no name": "takes a logger with no name: get_logger() reads __name__ off the calling frame",
    "root logger": "sends a record through the root logger, which carries no name",
}

# A script of the cycle keeps ``__name__``, or emits through the root logger, only by being named here with what makes
# it an exception. None today: since T-388 every script of ``ETL_SCRIPTS`` names its logger. A script that takes the
# root logger object to tune it is no exception (``logging.getLogger().setLevel(...)`` under ``--debug``, in three of
# ``goldigging``): it sends no record through it, and the guard does not count it.
ALLOWED: dict[str, str] = {}

# The scripts T-388 gave a name: the twenty-one that took it with ``__name__`` and the five wrappers of YouTube; and
# ``stackexchange_etl``, which named its logger by hand until T-431.
NAMED_IN_T388 = frozenset(
    {
        "src/etl/ai_platforms/ollama_library_etl.py",
        "src/etl/arxiv/alphaxiv_trending_etl.py",
        "src/etl/benchmarks/bridgebench_etl.py",
        "src/etl/benchmarks/livebench_etl.py",
        "src/etl/benchmarks/model_leaderboard_etl.py",
        "src/etl/benchmarks/openrouter_models_etl.py",
        "src/etl/courses/aws_skill_builder_etl.py",
        "src/etl/courses/gcp_skills_boost_etl.py",
        "src/etl/courses/ms_applied_skills_etl.py",
        "src/etl/expanded/kaggle_etl.py",
        "src/etl/expanded/stackexchange_etl.py",
        "src/etl/github/github_trending_etl.py",
        "src/etl/github/trendshift_etl.py",
        "src/etl/goldigging/goldigging_youtube_daily_1.py",
        "src/etl/goldigging/goldigging_youtube_daily_2.py",
        "src/etl/goldigging/goldigging_youtube_main_0.py",
        "src/etl/goldigging/goldigging_youtube_main_1.py",
        "src/etl/goldigging/goldigging_youtube_main_2.py",
        "src/etl/skills_mcp/artifacta_etl.py",
        "src/etl/skills_mcp/github_mcp_etl.py",
        "src/etl/skills_mcp/linkly_etl.py",
        "src/etl/skills_mcp/mcpso_etl.py",
        "src/etl/skills_mcp/skills_sh_etl.py",
        "src/etl/skills_mcp/smithery_etl.py",
        "src/etl/stl/makerworld_etl.py",
        "src/etl/stl/printables_etl.py",
        "src/etl/youtube_shorts_ocr_etl.py",
    }
)

# The six scripts of the package of goldigging that named their logger by hand until N7: a name of one's own choosing
# hides which module wrote a line, and two scripts under one name merge their lines. One of them, ``goldigging_youtube_posts``,
# is no entry of the cycle: its five wrappers call its ``main``, so it is read here by its path and not off ``ETL_SCRIPTS``.
NAMED_IN_N7 = frozenset(
    {
        "src/etl/goldigging/abtorrents_etl.py",
        "src/etl/goldigging/epic_free_games_etl.py",
        "src/etl/goldigging/goldigging_deeplearningai_courses.py",
        "src/etl/goldigging/goldigging_scavenging_etl.py",
        "src/etl/goldigging/goldigging_youtube_posts.py",
        "src/etl/goldigging/humble_books_etl.py",
    }
)


def _dotted(script: str) -> str:
    """The dotted path of a script: the name its logger takes."""
    return script.removesuffix(".py").replace("/", ".")


def _name_argument(call: ast.Call) -> ast.AST | None:
    """The first positional argument of a call, else the one its ``name`` keyword holds."""
    if call.args:
        return call.args[0]
    return next((keyword.value for keyword in call.keywords if keyword.arg == "name"), None)


def _reads_logging(node: ast.AST, attribute: str) -> bool:
    """Whether the expression is ``logging.<attribute>``."""
    return isinstance(node, ast.Attribute) and node.attr == attribute and isinstance(node.value, ast.Name) and node.value.id == "logging"


def _built_from_the_module_name(node: ast.AST) -> bool:
    """Whether ``__name__`` is anywhere in the expression: ``__name__``, ``__name__ + ".child"``, an f-string."""
    return any(isinstance(part, ast.Name) and part.id == "__name__" for part in ast.walk(node))


def _is_the_root_logger(node: ast.AST) -> bool:
    """Whether the expression is ``logging.getLogger()`` or ``logging.getLogger("")``: the root logger."""
    if not isinstance(node, ast.Call) or not _reads_logging(node.func, "getLogger"):
        return False
    name = _name_argument(node)
    return name is None or (isinstance(name, ast.Constant) and name.value in ("", None))


def violations(source: str) -> list[tuple[int, str]]:
    """Where a script names its logger with the module's name, takes none, or sends a record to the root logger.

    Each is ``(line, kind)`` with a kind of ``WHY``. A script run by its path is ``__main__``, so a logger named with
    ``__name__`` is called ``__main__`` in the common log, and one taken with no name is too: ``get_logger()`` reads
    the module's name off the calling frame. Tuning a logger (its level, its handlers) writes no record.
    """
    tree = ast.parse(source)
    root_logger_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and _is_the_root_logger(node.value):
            targets = node.targets if isinstance(node, ast.Assign) else (node.target,)
            root_logger_names.update(target.id for target in targets if isinstance(target, ast.Name))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _name_argument(node)
        takes_a_logger = (isinstance(node.func, ast.Name) and node.func.id == "get_logger") or _reads_logging(node.func, "getLogger")
        if takes_a_logger and name is not None and _built_from_the_module_name(name):
            found.append((node.lineno, "__name__"))
        elif isinstance(node.func, ast.Name) and node.func.id == "get_logger" and name is None:
            found.append((node.lineno, "no name"))
        elif isinstance(node.func, ast.Attribute) and node.func.attr in WRITES_A_RECORD:
            sender = node.func.value
            through_the_library = isinstance(sender, ast.Name) and sender.id == "logging"
            if through_the_library or _is_the_root_logger(sender) or (isinstance(sender, ast.Name) and sender.id in root_logger_names):
                found.append((node.lineno, "root logger"))
    return sorted(found)


def _offenders(root: Path, scripts: Iterable[str], allowed: Mapping[str, str]) -> list[str]:
    """Every script that logs without a name of its own, where, and the name it takes; those on ``allowed`` are not read."""
    found = []
    for script in scripts:
        if script in allowed:
            continue
        for line, kind in violations((root / script).read_text(encoding="utf-8")):
            found.append(f"{script}:{line}: {WHY[kind]}; a script of the cycle names it {_dotted(script)}")
    return found


def _module_level_logger_names(source: str) -> list[str]:
    """What each ``logger = get_logger("...")`` at the module level of a script names."""
    names = []
    for statement in ast.parse(source).body:
        if not isinstance(statement, ast.Assign) or not isinstance(statement.value, ast.Call):
            continue
        call = statement.value
        named_logger = any(isinstance(target, ast.Name) and target.id == "logger" for target in statement.targets)
        if named_logger and isinstance(call.func, ast.Name) and call.func.id == "get_logger":
            name = _name_argument(call)
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                names.append(name.value)
    return names


def test_no_script_of_the_cycle_logs_without_a_name() -> None:
    """Every entry of ETL_SCRIPTS: no ``__name__``, no nameless ``get_logger()``, no record through the root logger."""
    offenders = _offenders(REPO_ROOT, orch.ETL_SCRIPTS, ALLOWED)
    assert offenders == [], "\n".join(offenders)
    assert not ALLOWED.keys() - set(orch.ETL_SCRIPTS), "an allowed script that left the cycle: " + ", ".join(sorted(ALLOWED.keys() - set(orch.ETL_SCRIPTS)))


def test_a_script_on_the_list_is_not_read(tmp_path: Path) -> None:
    """The list is the one way in: a script on it is spared, the same script off it is named."""
    (tmp_path / "x.py").write_text("import logging\n\nlogging.info('one line')\n", encoding="utf-8")
    assert _offenders(tmp_path, ["x.py"], {}) == ["x.py:3: " + WHY["root logger"] + "; a script of the cycle names it x"]
    assert _offenders(tmp_path, ["x.py"], {"x.py": "written before T-388"}) == []


def test_the_launcher_sends_no_record_through_the_root_logger() -> None:
    """The launcher is run by its path, like a script of the cycle, and is not one of them: read apart.

    The fatal line of its ``main()`` went through the root logger, which carries no name, until T-472.
    """
    found = violations((REPO_ROOT / "src" / "launcher" / "main.py").read_text(encoding="utf-8"))
    assert [kind for _, kind in found] == [], "the launcher names it src.launcher.main: " + ", ".join(f"{line}: {WHY[kind]}" for line, kind in found)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param("logger = get_logger(__name__)", ["__name__"], id="get_logger of the module name"),
        pytest.param("logger = get_logger(name=__name__)", ["__name__"], id="get_logger of the name keyword"),
        pytest.param("logger = get_logger(f'{__name__}.child')", ["__name__"], id="a name built from __name__"),
        pytest.param("def fetch():\n    return get_logger(__name__).info('fetched')", ["__name__"], id="inside a function"),
        pytest.param("logger = logging.getLogger(__name__)", ["__name__"], id="the library's getLogger of __name__"),
        pytest.param("logger = get_logger()", ["no name"], id="get_logger with no argument"),
        pytest.param("logger = get_logger(extra_fields={'etl': 'x'})", ["no name"], id="get_logger with its other keyword alone"),
        pytest.param('logging.info("started")', ["root logger"], id="logging.info"),
        pytest.param('logging.error("failed")\nlogging.exception("failed")', ["root logger", "root logger"], id="logging.error and logging.exception"),
        pytest.param('logging.getLogger().error("failed")', ["root logger"], id="on getLogger() in one expression"),
        pytest.param('logging.getLogger("").warning("w")', ["root logger"], id="on getLogger of an empty string"),
        pytest.param('root = logging.getLogger()\n\n\ndef main():\n    root.error("failed")', ["root logger"], id="through a name bound to the root logger"),
        pytest.param("logging.getLogger().setLevel(logging.DEBUG)", [], id="tuning the level of the root logger"),
        pytest.param("logging.basicConfig(level=logging.INFO)", [], id="basicConfig"),
        pytest.param('logging.getLogger("urllib3").setLevel(logging.INFO)', [], id="tuning the level of a library logger"),
        pytest.param("logger = logging.getLogger(__name__)\nlogger.setLevel(logging.DEBUG)", ["__name__"], id="a logger named with the module name counts, tuned or not"),
        pytest.param('logger = get_logger("src.etl.goldigging.goldigging_youtube_main_0")\nlogger.info("one group")\nlogger.error("a problem")', [], id="a logger named with the path of its script"),
    ],
)
def test_what_the_guard_counts(source: str, expected: list[str]) -> None:
    """On shapes the cycle no longer holds, so that the next one is caught: where it logs, not where it is written."""
    assert [kind for _, kind in violations(source)] == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('logger = get_logger("src.etl.a.b_c")', ["src.etl.a.b_c"], id="one name at the module level"),
        pytest.param('logger = get_logger("a")\nlogger = get_logger("b")', ["a", "b"], id="the last one counts, and the one before it"),
        pytest.param('logger = logging.getLogger("a")', [], id="not get_logger"),
        pytest.param('self.logger = get_logger("a")', [], id="not the module's own logger"),
        pytest.param('def fetch():\n    logger = get_logger("a")', [], id="inside a function"),
    ],
)
def test_what_the_module_level_reader_reads(source: str, expected: list[str]) -> None:
    assert _module_level_logger_names(source) == expected


def test_the_scripts_of_t388_name_their_own_path() -> None:
    """Each of the 27 names its logger with its own dotted path.

    The five wrappers of YouTube are near copies of one another: two of them under one name would again merge the
    lines of two groups, and ``main_0`` and ``main_1`` fetch two halves of one theme at the same time.
    """
    assert set(orch.ETL_SCRIPTS) >= NAMED_IN_T388, "a script of the list that left the cycle"
    wrong = []
    for script in sorted(NAMED_IN_T388):
        named = _module_level_logger_names((REPO_ROOT / script).read_text(encoding="utf-8"))
        if named != [_dotted(script)]:
            wrong.append(f"{script} names {named}, not {_dotted(script)}")
    assert wrong == [], "\n".join(wrong)


def test_the_six_scripts_that_named_their_logger_by_hand_name_their_own_path() -> None:
    """Each of the six names its logger with its own dotted path, so that a name by hand cannot come back."""
    assert not NAMED_IN_N7 & NAMED_IN_T388, "a script is on both lists"
    wrong = []
    for script in sorted(NAMED_IN_N7):
        path = REPO_ROOT / script
        assert path.is_file(), f"a script of the list that is gone: {script}"
        named = _module_level_logger_names(path.read_text(encoding="utf-8"))
        if named != [_dotted(script)]:
            wrong.append(f"{script} names {named}, not {_dotted(script)}")
    assert wrong == [], "\n".join(wrong)


# --- Every module names its logger with its own path (T-472) ---
# The readers above saw the ``logger = get_logger("...")`` of the module level alone, and only in the scripts of the cycle: a
# logger named by hand inside ``main()`` or on ``self`` was invisible, and seventy-two modules named theirs with another
# literal, most with the name of their class and eleven of them away from the module level. Every call is read here, at any
# depth, and a literal that is not the dotted path of its module is named. ``PENDING`` holds what is left, each entry with the
# one literal its module gives today. An entry leaves the table when its module takes its path. ``STAYS`` holds the two that are
# never asked: the file of T-384, which is the user's, and the dead module of T-373.
# :func:`table_errors` reads both against the tree, so that the table only shrinks: a module that names another literal and has
# no entry for it; an entry whose module no longer names another literal, or is gone. ``PENDING`` is empty since T-469 named the
# logger of the package registry by its path.
PENDING: dict[str, str] = {}

STAYS: dict[str, str] = {
    "src/etl/news/news_get_gooddevs.py": "T-384: the file is the user's, and is never opened by hand",
    "src/miners/crypto_sentiment_miner.py": "dead: out of the cycle, imported by no module; T-373 is the user's decision",
}


def _constants_named(source: str) -> list[tuple[int, str]]:
    """Where a module calls ``get_logger`` with a literal, at any depth, and the literal.

    ``get_logger(f"ETL.{name}")`` and ``get_logger(__name__)`` name no literal and are not read here: the base class builds
    one logger per instance that way. The other seven that built a name at run time name the path of their class since T-497,
    read by ``Tests/unit/test_instance_logger_names.py``. ``logging.getLogger("urllib3")`` is the library's, and tunes a logger the
    module does not own.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "get_logger":
            name = _name_argument(node)
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                found.append((node.lineno, name.value))
    return sorted(found)


# What the walk of the tree leaves out, besides the hidden folders: the tests build loggers of their own with made-up names
# (T-491 reads them), and the rest holds what a run or a deploy leaves behind, never code of the repository.
NOT_CODE = frozenset({"Tests", "__pycache__", "data", "logs", "backups", "node_modules"})


def _modules_under(root: Path) -> list[str]:
    """Every ``.py`` of the tree outside ``Tests`` and the hidden folders, with the paths git prints.

    Under ``src`` first, as before T-497. Since T-497 the rest of the tree is read as well: ``run_backup.py`` at the root named
    its logger ``RunBackup`` and no guard saw it. The hidden folders (``.venv``, ``.agents``, ``.zcode``) hold what a run leaves
    behind and the tools of the agents, not code of the repository.
    """
    modules = []
    for folder, subfolders, names in os.walk(root):
        subfolders[:] = sorted(name for name in subfolders if not name.startswith(".") and name not in NOT_CODE)
        modules.extend(Path(folder, name).relative_to(root).as_posix() for name in names if name.endswith(".py"))
    return sorted(modules)


def _named_by_hand(modules: Iterable[str], root: Path, stays: Mapping[str, str]) -> list[tuple[str, int, str, str]]:
    """Every literal that is not the path of its module, in the modules that are not on ``stays``: ``(module, line, literal, path)``."""
    found = []
    for module in modules:
        if module in stays:
            continue
        for line, named in _constants_named((root / module).read_text(encoding="utf-8")):
            if named != _dotted(module):
                found.append((module, line, named, _dotted(module)))
    return found


def _others(modules: Iterable[str], root: Path, table: Mapping[str, str]) -> dict[str, list[str]]:
    """For each module of ``table`` that exists, the literals it names that are not its path: what makes its entry true."""
    found = {}
    for module in modules:
        if module in table:
            named = _constants_named((root / module).read_text(encoding="utf-8"))
            found[module] = sorted({literal for _, literal in named if literal != _dotted(module)})
    return found


def table_errors(modules: Iterable[str], root: Path, pending: Mapping[str, str], stays: Mapping[str, str]) -> list[str]:
    """Everything that is wrong with the two tables for these modules, one line each.

    A module that names a literal that is not its path and no entry says that literal (an entry says the one literal its
    module names: it covers no other); an entry whose module no longer names another literal, or is gone. A module on
    ``stays`` is not read for its literals.
    """
    modules = list(modules)
    found = [f"{module}:{line} names it {named!r}, not {path}" for module, line, named, path in _named_by_hand(modules, root, stays) if pending.get(module) != named]
    found.extend(f"an entry whose module no longer names another literal: take it out: {module}" for module, others in _others(modules, root, {**pending, **stays}).items() if not others)
    found.extend(f"an entry whose module is gone: {module}" for module in sorted(pending.keys() | stays.keys()) if module not in modules)
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param('logger = get_logger("src.etl.a.b_c")', [(1, "src.etl.a.b_c")], id="one at the module level"),
        pytest.param('def main():\n    logger = get_logger("Main")', [(2, "Main")], id="inside a function"),
        pytest.param('class A:\n    def __init__(self):\n        self.logger = get_logger("A")', [(3, "A")], id="on self"),
        pytest.param('logger = get_logger(name="a")', [(1, "a")], id="the name keyword"),
        pytest.param('logger = get_logger(f"ETL.{name}")', [], id="an f-string is no literal"),
        pytest.param("logger = get_logger(__name__)", [], id="the module's name is no literal"),
        pytest.param('logger = get_logger("a" + ".b")', [], id="a sum of literals is no literal"),
        pytest.param('logger = logging.getLogger("a")', [], id="the library is not read"),
        pytest.param('a = get_logger("src.etl.a")\nb = get_logger("other")\nc = get_logger("src.etl.a")', [(1, "src.etl.a"), (2, "other"), (3, "src.etl.a")], id="every call, in the order of the lines"),
    ],
)
def test_what_the_constant_reader_reads(source: str, expected: list[tuple[int, str]]) -> None:
    """A logger named by hand inside ``main()`` or on ``self`` was invisible to the reader of the module level."""
    assert _constants_named(source) == expected


def _a_tree(tmp_path: Path) -> Path:
    """A repository of three modules: one names its path, two name a class."""
    (tmp_path / "src" / "news").mkdir(parents=True)
    (tmp_path / "src" / "news" / "one.py").write_text('logger = get_logger("src.news.one")\n', encoding="utf-8")
    (tmp_path / "src" / "news" / "two.py").write_text('logger = get_logger("TwoETL")\n', encoding="utf-8")
    (tmp_path / "src" / "three.py").write_text('def main():\n    logger = get_logger("Three")\n', encoding="utf-8")
    return tmp_path


def test_a_module_that_names_another_literal_is_named_and_one_that_stays_is_not(tmp_path: Path) -> None:
    root = _a_tree(tmp_path)
    modules = _modules_under(root)
    assert modules == ["src/news/one.py", "src/news/two.py", "src/three.py"]
    assert _named_by_hand(modules, root, {}) == [("src/news/two.py", 1, "TwoETL", "src.news.two"), ("src/three.py", 2, "Three", "src.three")]
    assert _named_by_hand(modules, root, {"src/three.py": "stays"}) == [("src/news/two.py", 1, "TwoETL", "src.news.two")]


def test_an_entry_is_true_while_its_module_names_another_literal(tmp_path: Path) -> None:
    root = _a_tree(tmp_path)
    modules = _modules_under(root)
    table = {"src/news/two.py": "TwoETL", "src/news/one.py": "OneETL", "src/gone.py": "Gone"}  # the last two are stale
    assert _others(modules, root, table) == {"src/news/two.py": ["TwoETL"], "src/news/one.py": []}


def test_the_tables_are_read_against_the_tree(tmp_path: Path) -> None:
    """Each kind of error alone, on the tree of three modules, and two at once.

    The three asserts of the rule were read here by nothing: a table that lied, with a module that still named another literal,
    passed the rule.
    """
    root = _a_tree(tmp_path)
    modules = _modules_under(root)
    two = "src/news/two.py:1 names it 'TwoETL', not src.news.two"
    three = "src/three.py:2 names it 'Three', not src.three"
    stale = "an entry whose module no longer names another literal: take it out: src/news/one.py"
    gone = "an entry whose module is gone: src/gone.py"
    right = {"src/news/two.py": "TwoETL", "src/three.py": "Three"}
    assert table_errors(modules, root, {}, {}) == [two, three]
    assert table_errors(modules, root, right, {}) == []
    assert table_errors(modules, root, {"src/news/two.py": "TwoETL"}, {"src/three.py": "the file is the user's"}) == []
    assert table_errors(modules, root, {"src/news/two.py": "Two", "src/three.py": "Three"}, {}) == [two]
    assert table_errors(modules, root, {**right, "src/news/one.py": "OneETL"}, {}) == [stale]
    assert table_errors(modules, root, {**right, "src/gone.py": "Gone"}, {}) == [gone]
    assert table_errors(modules, root, {}, {"src/gone.py": "dead"}) == [two, three, gone]
    assert table_errors(modules, root, {"src/news/two.py": "Two", "src/news/one.py": "OneETL", "src/gone.py": "Gone"}, {}) == [two, three, stale, gone]


def test_every_module_of_the_tree_is_read_save_the_tests_and_what_a_run_leaves(tmp_path: Path) -> None:
    """Under ``src``, the root, ``scripts`` and ``deployment`` are read; ``Tests``, a hidden folder and what a run leaves behind are not."""
    for relative in ("src/pkg/mod.py", "run_double.py", "scripts/tool.py", "deployment/ship.py", "Tests/unit/test_x.py", ".venv/Lib/site.py", "data/junk.py", "src/pkg/__pycache__/x.py"):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")

    assert _modules_under(tmp_path) == ["deployment/ship.py", "run_double.py", "scripts/tool.py", "src/pkg/mod.py"]


def test_every_module_names_its_logger_with_its_own_path() -> None:
    """No module of the repository outside ``Tests`` calls ``get_logger`` with a literal that is not its own dotted path, but those on the
    tables.

    Every module is read, not the scripts of the cycle alone: a helper run by its path logs under the name it chose just the same.
    Since T-497 the scripts of the root and of ``scripts`` are read too, where ``run_backup.py`` named its logger ``RunBackup``.
    What is wrong with the tables is read by :func:`table_errors`, which the test above reads on a tree of its own.
    """
    modules = _modules_under(REPO_ROOT)
    assert len(modules) > 300, len(modules)
    assert not PENDING.keys() & STAYS.keys(), "a module on two tables"
    errors = table_errors(modules, REPO_ROOT, PENDING, STAYS)
    assert errors == [], "\n".join(errors)
