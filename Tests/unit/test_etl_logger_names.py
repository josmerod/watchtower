"""No script of the cycle logs under ``__main__`` nor through the root logger (T-388), and no module names its logger with another literal (T-472).

``run_all_etl_orchestrator.run_script`` runs every entry of ``ETL_SCRIPTS`` by its path, so in that process
``__name__`` is ``__main__``. Twenty-one scripts took their logger with ``get_logger(__name__)`` and had that one
name between them in the common log; the five wrappers of YouTube sent their lines to the root logger, which has
none. A script of the cycle names its logger with its own dotted path: ``get_logger("src.etl.<package>.<module>")``.
Since T-472 every module under ``src`` does, at any depth in the call.

Each script is read as a syntax tree: nothing of ``src`` is imported. A tree does not say where a name comes from,
so ``get_logger`` is taken for what the scripts import from ``src.utils.logging`` and ``logging`` for the library's.
"""

import ast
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

# The seven scripts of the package of goldigging that named their logger by hand until N7: a name of one's own choosing
# hides which module wrote a line, and two scripts under one name merge their lines. One of them, ``goldigging_youtube_posts``,
# is no entry of the cycle: its five wrappers call its ``main``, so it is read here by its path and not off ``ETL_SCRIPTS``.
NAMED_IN_N7 = frozenset(
    {
        "src/etl/goldigging/abtorrents_etl.py",
        "src/etl/goldigging/audible_releases_etl.py",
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
        takes_a_logger = isinstance(node.func, ast.Name) and node.func.id == "get_logger" or _reads_logging(node.func, "getLogger")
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
    assert NAMED_IN_T388 <= set(orch.ETL_SCRIPTS), "a script of the list that left the cycle"
    wrong = []
    for script in sorted(NAMED_IN_T388):
        named = _module_level_logger_names((REPO_ROOT / script).read_text(encoding="utf-8"))
        if named != [_dotted(script)]:
            wrong.append(f"{script} names {named}, not {_dotted(script)}")
    assert wrong == [], "\n".join(wrong)


def test_the_seven_scripts_that_named_their_logger_by_hand_name_their_own_path() -> None:
    """Each of the seven names its logger with its own dotted path, so that a name by hand cannot come back."""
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
# depth, and a literal that is not the dotted path of its module is named. The two tables hold what is left, each entry with
# the name it gives today: the package of news, and everything else. An entry leaves its table when its module takes its path,
# and an entry whose module no longer names another literal fails the rule, so the tables only shrink. ``STAYS`` holds the two
# that are never asked: the file of T-384, which is the user's, and the dead module of T-373.
PENDING_NEWS: dict[str, str] = {
    "src/etl/news/microsiervos_etl.py": "MicrosiervosETL",
    "src/etl/news/news_get_arstechnica.py": "ArsTechnicaETL",
    "src/etl/news/news_get_azure_blog.py": "AzureBlogETL",
    "src/etl/news/news_get_bensbites.py": "BensBitesETL",
    "src/etl/news/news_get_changelog.py": "ChangelogETL",
    "src/etl/news/news_get_cloud_updates.py": "CloudUpdatesETL",
    "src/etl/news/news_get_devto.py": "DevtoETL",
    "src/etl/news/news_get_futuretools.py": "FutureToolsETL",
    "src/etl/news/news_get_genai_medium.py": "MediumGenAIETL",
    "src/etl/news/news_get_google_ai_blog.py": "GoogleAIBlogETL",
    "src/etl/news/news_get_hackernews_ask.py": "HackerNewsAskETL",
    "src/etl/news/news_get_hn_frontpage.py": "HNFrontPageETL",
    "src/etl/news/news_get_indiehackers.py": "IndieHackersETL",
    "src/etl/news/news_get_infoq.py": "InfoQETL",
    "src/etl/news/news_get_kagi.py": "KagiRSSETL",
    "src/etl/news/news_get_kdnuggets.py": "KDnuggetsETL",
    "src/etl/news/news_get_lemmy.py": "LemmyETL",
    "src/etl/news/news_get_lobsters.py": "LobstersETL",
    "src/etl/news/news_get_medium.py": "MediumGeneralETL",
    "src/etl/news/news_get_meneame.py": "MeneameETL",
    "src/etl/news/news_get_mit_techreview.py": "MITTechReviewETL",
    "src/etl/news/news_get_newsapi.py": "NewsApiETL",
    "src/etl/news/news_get_phoronix.py": "PhoronixETL",
    "src/etl/news/news_get_podcasts.py": "PodcastsETL",
    "src/etl/news/news_get_producthunt_radar.py": "ProductHuntRadarETL",
    "src/etl/news/news_get_selfhosted.py": "SelfHostedETL",
    "src/etl/news/news_get_spanish_tech.py": "SpanishTechETL",
    "src/etl/news/news_get_sth.py": "ServeTheHomeETL",
    "src/etl/news/news_get_techcrunch.py": "TechCrunchETL",
    "src/etl/news/news_get_thenewstack.py": "TheNewStackETL",
    "src/etl/news/news_get_tldr.py": "TldrETL",
    "src/etl/news/news_get_uneed.py": "UneedETL",
    "src/etl/news/news_get_unraid_forums.py": "UnraidForumsETL",
    "src/etl/news/news_get_valencia_local.py": "ValenciaLocalETL",
    "src/etl/news/news_get_venturebeat.py": "VentureBeatETL",
    "src/etl/news/news_get_verge_ai.py": "VergeAIETL",
    "src/etl/news/news_get_wired.py": "WiredETL",
    "src/etl/news/news_get_xataka.py": "XatakaETL",
    "src/etl/news/news_get_ycombinator.py": "YCombinatorETL",
    "src/etl/news/reddit_oauth.py": "RedditOAuth",
    "src/etl/news/reddit_unified_etl.py": "RedditUnifiedETL",
    "src/etl/news/xteink_firmware_etl.py": "XteinkFirmwareETL",
}

PENDING_REST: dict[str, str] = {
    "src/etl/ai_platforms/replicate_explore_playwright_etl.py": "ReplicateExploreETL",
    "src/etl/ai_platforms/replicate_models_etl.py": "ReplicateModelsETL",
    "src/etl/analytics/trends_etl.py": "TrendsETL",
    "src/etl/analytics/weekly_digest_etl.py": "WeeklyDigestETL",
    "src/etl/arxiv/hf_daily_papers_etl.py": "HFDailyPapersETL",
    "src/etl/base.py": "ETL.retry",
    "src/etl/expanded/github_analytics_etl.py": "GithubAnalyticsETL",
    "src/etl/expanded/hashnode_etl.py": "HashnodeETL",
    "src/etl/expanded/newsapi_etl.py": "NewsApiETL",
    "src/etl/expanded/openalex_etl.py": "OpenAlexETL",
    "src/etl/expanded/package_registry_etl.py": "PackageRegistryETL",
    "src/etl/fourchan/fourchan_generals_etl.py": "ETL.4chan_generals",
    "src/etl/games/games_get_deals.py": "Games_ETL",
    "src/etl/games/games_get_humblebundles.py": "HumbleBundleETL",
    "src/etl/games/games_get_itchio_trending.py": "ItchIo_Trending_ETL",
    "src/etl/games/games_tracker_common.py": "Games_Trackers_ETL",
    "src/etl/github/stack_eol_etl.py": "StackEolETL",
    "src/etl/github/stack_releases_etl.py": "StackReleasesETL",
    "src/etl/intelligence/lesswrong_etl.py": "LessWrongETL",
    "src/etl/intelligence/nvd_cve_etl.py": "ETL.NVD",
    "src/etl/markets/coingecko_etl.py": "CoinGeckoETL",
    "src/etl/neurodivergent/adhd_friendly_locations_etl.py": "ETL.ADHDFriendlyLocations",
    "src/etl/price_watch/common.py": "PriceWatch_ETL",
    "src/etl/security/osv_stack_advisories_etl.py": "OsvStackAdvisoriesETL",
    "src/etl/security/security_feeds_etl.py": "SecurityFeedsETL",
    "src/intelligence/recommendation_engine.py": "LearningPathOptimizer | RecommendationEngine",
    "src/launcher/health_monitor.py": "HealthMonitor",
    "src/launcher/main.py": "ETLScheduler | WatchtowerLauncher",
    "src/utils/course_deduplication.py": "course_deduplication",
    "src/utils/retry.py": "watchtower.retry",
}

STAYS: dict[str, str] = {
    "src/etl/news/news_get_gooddevs.py": "T-384: the file is the user's, and is never opened by hand",
    "src/miners/crypto_sentiment_miner.py": "dead: out of the cycle, imported by no module; T-373 is the user's decision",
}


def _constants_named(source: str) -> list[tuple[int, str]]:
    """Where a module calls ``get_logger`` with a literal, at any depth, and the literal.

    ``get_logger(f"ETL.{name}")`` and ``get_logger(__name__)`` name no literal and are not read here: the base class builds
    one logger per instance that way. ``logging.getLogger("urllib3")`` is the library's, and tunes a logger the module does not own.
    """
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "get_logger":
            name = _name_argument(node)
            if isinstance(name, ast.Constant) and isinstance(name.value, str):
                found.append((node.lineno, name.value))
    return sorted(found)


def _modules_under(root: Path) -> list[str]:
    """Every ``.py`` under ``src``, with the paths git prints."""
    return sorted(path.relative_to(root).as_posix() for path in (root / "src").rglob("*.py"))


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


def test_every_module_names_its_logger_with_its_own_path() -> None:
    """No module under ``src`` calls ``get_logger`` with a literal that is not its own dotted path, but those on the tables.

    Every module is read, not the scripts of the cycle alone: a helper run by its path logs under the name it chose just the
    same. An entry whose module no longer names another literal, or is gone, is an error too: the entry goes out.
    """
    modules = _modules_under(REPO_ROOT)
    assert len(modules) > 300, len(modules)
    pending = {**PENDING_NEWS, **PENDING_REST}
    assert not (PENDING_NEWS.keys() & PENDING_REST.keys()) and not (pending.keys() & STAYS.keys()), "a module on two tables"
    wrong = [f"{module}:{line} names it {named!r}, not {path}" for module, line, named, path in _named_by_hand(modules, REPO_ROOT, STAYS) if module not in pending]
    assert wrong == [], "\n".join(wrong)
    stale = sorted(module for module, others in _others(modules, REPO_ROOT, {**pending, **STAYS}).items() if not others)
    assert stale == [], "an entry whose module no longer names another literal: take it out: " + ", ".join(stale)
    gone = sorted((pending.keys() | STAYS.keys()) - set(modules))
    assert gone == [], "an entry whose module is gone: " + ", ".join(gone)
