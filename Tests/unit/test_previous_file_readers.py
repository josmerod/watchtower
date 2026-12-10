"""Under ``src`` every reader that still takes a file as empty is on a list, with its reason (T-496).

A file of the run before that keeps what no run reads again (a first sighting, a record the source no longer lists, the
rows of a registry that gave none) is read through ``read_previous``: one that cannot be read whole ends the run, and
nothing is written over it. Until 2026-12-09 most of these readers answered an empty value instead, and the run wrote the
file again from what it read alone.

This file walks every module of ``src`` and finds every function that still does it: a ``try``
that reads a file, and an ``except`` that catches a read error, or everything, and does not raise. Each one is in
``ALLOWED`` with the reason it may: a cache, which the source gives again; an aggregator over the files of many sources;
the file of another owner, which is never written here; the notes a run keeps about itself; a pacer of requests; a file
of the repository; or a question left to the user. A reader that is not on the list fails: read it through
``read_previous`` when its file keeps what no run reads again, or add its row with a reason that names one of the
classes. A row whose reader is gone fails too.

What the walk cannot see: a read made inside a helper the ``try`` calls, and a reader written without a ``try``. Those
are read by hand at each wave. Until 2026-12-09 the walk kept to ``src/etl`` and ``src/watchers``, the two packages that
own files under ``data/``, and the readers elsewhere (the dashboard, the services, the utils) were counted once and left
for the user's review; they are walked too now (T-505). The two in-place writers that count had found, the saved items
and the custom shortcuts, were fixed whole since (T-504): each reads the file whole right before it writes, and changes
nothing when it cannot. Their reads stay lenient so the page renders over a damaged file, and neither writes over the
file it reads.

The module of T-384 is skipped by name and never opened.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).resolve().parents[2]
NOT_WALKED = "etl/news/news_get_gooddevs.py"  # the user's row T-384
# How a file is opened or read: the builtin, a method of a path or of a handle, the loader of a handle
METHODS = {"read_text", "read_bytes", "read", "readline", "readlines", "load"}
WRITE_MODES = ("w", "a", "x", "+")
# What a handler must catch to take a file that is there as empty: the errors of a read, or everything
READ_ERRORS = {"Exception", "BaseException", "OSError", "IOError", "ValueError", "JSONDecodeError", "UnicodeDecodeError", "UnicodeError", "DecodeError", "ETLError", "WatchtowerError", "PermissionError", "IsADirectoryError", "NotADirectoryError"}
CLASSES = ("CACHE", "AGGREGATOR", "ANOTHER'S", "BOOKKEEPING", "PACER", "REPO", "QUESTION")

# module:function:except clause -> why this reader may keep a default
ALLOWED = {
    # --- caches: the source gives them again, and a lost one costs requests, never a record ---#
    "etl/arxiv/arxiv_etl.py:_previous_github_info:(OSError, ValueError)": "CACHE: the GitHub fields of the previous papers are asked again whenever the keyless quota lets a lookup through (T-344). A run that failed here would take every paper of the tab stale for an enrichment; one line at WARNING says that none are kept.",
    "etl/arxiv/hf_daily_papers_etl.py:load_citation_cache:(OSError, ValueError)": "CACHE: the citation counts are asked again; an empty cache costs requests.",
    "etl/benchmarks/model_leaderboard_etl.py:_read_modelsdev_cache:(OSError, ValueError)": "CACHE: the models.dev catalog, which the next run asks for again, without an ETag; one line says so.",
    "etl/games/exchange_rates.py:load_rate:(OSError, ValueError)": "CACHE: the last good rate, which a run keeps for a day the API does not answer. The API is asked first; without a rate the tracker has no price for that run.",
    "etl/news/valencia_events/geocode.py:load_cache:(OSError, ValueError)": "CACHE: the geocoding cache; a place it no longer holds is asked again.",
    "etl/news/valencia_events/pages.py:load_pages:(OSError, ValueError)": "CACHE: the pages cache; a page it no longer holds is read again.",
    # --- aggregators: the files of many sources, one of them skipped ---#
    "etl/analytics/trends_etl.py:_load_source_items:(json.JSONDecodeError, OSError)": "AGGREGATOR: the snapshot of each news source is read to count terms, and one that cannot be read is skipped with a line. The terms are rebuilt from the others, and no snapshot is written here.",
    "etl/analytics/weekly_digest_etl.py:_read_json:(json.JSONDecodeError, OSError)": "AGGREGATOR: the digest reads many files the ETLs left and skips one it cannot read, with a line. Nothing of them is written here.",
    # --- the file of another owner, which is never written here ---#
    "etl/arxiv/arxiv_etl.py:ArxivETL.extract:Exception": "ANOTHER'S: the papers are the watcher's file, which the watcher writes again at its next check. A reading of nothing ends as an empty run, and the base class counts it.",
    "watchers/courses_watcher.py:load_catalogs:(json.JSONDecodeError, OSError)": "ANOTHER'S: the catalogs are the files of the course ETLs, which those ETLs write again. A line says which one could not be read.",
    "watchers/data_freshness_watcher.py:_items_of:(OSError, ValueError)": "ANOTHER'S: the file is an ETL's, read only to date its content. A line says it could not be read, and the watcher writes nothing over it.",
    # --- the notes a run keeps about itself: written again at the next run, or the next check ---#
    "etl/base.py:BaseETL._previous_run_summary:(OSError, ValueError)": "BOOKKEEPING: the summary of the run before, which this run writes again. One that is lost starts the streak of empty runs over (T-214), so a quiet source fails that many runs later.",
    "etl/run_summary.py:previous_run_summary:(OSError, ValueError)": "BOOKKEEPING: the summary of the run before, which the run writes again through this module. One that is lost starts the streak of empty runs over (T-214).",
    "watchers/base_watcher.py:BaseWatcher._load_state:Exception": "BOOKKEEPING: the state is what a watcher compares its value with. Taken as empty, the check is a first one again: what is lost is the change event of that one check, never a record, and the events of the checks before stay in their files.",
    "watchers/courses_watcher.py:CoursesWatcher._load_previous_catalogs:(json.JSONDecodeError, OSError)": "BOOKKEEPING: the snapshot of the catalogs at the check before, which the watcher writes again. One that is unusable makes the check a first one again, and what is lost is the announcements of that check.",
    # --- pacers of requests: taken as empty they make one more request, never one fewer ---#
    "etl/goldigging/goldigging_youtube_posts.py:read_fetch_state:(OSError, ValueError)": "PACER: the state dates the themes; taken as empty, every theme is due again. One more fetch, never one fewer, and one line says so.",
    "etl/news/reddit_unified_etl.py:load_state:(OSError, json.JSONDecodeError, ValueError)": "PACER: the id of the newest post of a group that pages is where the next run stops paging. Without it the run reads every page again, with one line at ERROR.",
    "etl/price_watch/state.py:read_state:(OSError, ValueError)": "PACER: the state only paces the requests. Taken as empty, every product and platform is read in that run, and one line at WARNING says so.",
    # --- a file of the repository ---#
    "etl/goldigging/goldigging_scavenging_etl.py:load_config:json.JSONDecodeError": "REPO: the configuration of the scavenging is a file of the repository, read with a line at ERROR. Nothing under data/ is read here.",
    # --- a question for the user ---#
    "etl/circuit_breaker.py:CircuitBreaker._load_state:Exception": "QUESTION: T-432 asks whether a failure the state cannot remember must count in the breaker. Until the user answers, a state that cannot be read is a circuit that was never open.",
    # --- outside the two packages: the walk of T-505 ---#
    # --- caches: what is asked again, or rebuilt ---#
    "utils/nlp_classifier.py:NLPContentClassifier.load_model:Exception": "CACHE: the trained model is a pickle the classifier itself saves; without it the next fit retrains it, and no record is lost. One line at ERROR says the load failed.",
    # --- the file of another owner, which is never written here ---#
    "services/content_search.py:_read_json:(OSError, json.JSONDecodeError, ValueError)": "ANOTHER'S: the search files are the news, radar, papers and releases the ETLs wrote; the search skips one it cannot read with a line, and writes nothing here.",
    "services/data_loader.py:load_data_from_file:json.JSONDecodeError": "ANOTHER'S: the file belongs to the ETL that writes it; this loader only hands its records to the tab or the endpoint that asked, and never writes over it.",
    "services/data_loader.py:load_data_from_file:Exception": "ANOTHER'S: the same file of the ETL that writes it; any other failure of the read is logged and the records are not handed over. Nothing is written here.",
    "services/watcher_events.py:_load_event:(OSError, ValueError)": "ANOTHER'S: the event files are the watcher's, one per check; this reader only shows them on the tab, and never writes over one it cannot read.",
    "web/dashboard/components/metrics_tab.py:MetricsManager._load_recent_history:Exception": "ANOTHER'S: the run summaries are BaseETL's, one pair per run; the tab reads them to count its recent history, and never writes over one it cannot read.",
    "web/dashboard/components/saved_items.py:_snapshot:(json.JSONDecodeError, OSError)": "ANOTHER'S: the saved items are the user's own work; this read-only snapshot renders the page, empty over a damaged file, and never writes. The write path reads the file whole right before it writes (T-504).",
    "web/dashboard/components/shortcuts_tab.py:_load_custom_raw:(OSError, ValueError)": "ANOTHER'S: the custom shortcuts are the user's own work; the page keeps reading the lenient way so it renders over a damaged file, and never writes. The save path gates on the whole-read check and replaces the file atomically (T-504).",
    "web/dashboard/components/shortcuts_tab.py:_custom_file_is_sound:(OSError, ValueError)": "ANOTHER'S: this read is the whole-read gate of the save path itself (T-504): a file that is there and cannot be read whole answers False, the save refuses, and the file is left as it is. Nothing is written from a default.",
    "web/dashboard/deduplication_utils.py:load_and_filter_data:Exception": "ANOTHER'S: the file belongs to the ETL that writes it; the tab reads it to mark duplicates on screen, and never writes over it.",
    "web/dashboard/health_monitor.py:HealthMonitor.read_per_etl_metrics:Exception": "ANOTHER'S: latest_metrics.json is the ETL's, written again by its next run; the monitor only dates and displays it, and never writes over it.",
    "web/dashboard/trend_utils.py:load_latest_trends:Exception": "ANOTHER'S: latest_trends.json is the trends ETL's, written again by its next run; the badge and the tab only display it, and never write.",
    # --- the notes a run keeps about itself, and the checks of its own soundness ---#
    "alerts/file_lock.py:_release:OSError": "BOOKKEEPING: the lock is this block's own marker, read to check the holder's mark and removed right after whatever the read said; no record of data/ is read here.",
    "utils/course_deduplication.py:deduplicate_courses_file:Exception": "BOOKKEEPING: a manual utility no script of the cycle calls (the coursera ETL imports the pure deduplicate_courses); its write sits in the same try after the read, so a failed read returns before it and the file is never written from a default.",
    "utils/etl_runs.py:read_runs:(OSError, ValueError)": "BOOKKEEPING: the runs aggregate is the notes the cycle keeps about itself; record_run rewrites it whole under the lock, and a read it cannot take costs a stale row on the dashboard, never a record.",
    "web/dashboard/health_monitor.py:HealthMonitor.read_latest_etl_metrics:Exception": "BOOKKEEPING: the runs aggregate again, read only to date the health of the dashboard; the next record_run writes it whole, and the monitor never writes over it.",
    "web/dashboard/health_monitor.py:HealthMonitor._can_read_data_files:Exception": "BOOKKEEPING: the dashboard's own soundness check over the two files it lives on, the runs aggregate and the shipped shortcuts catalog; a read it cannot take lowers the answer, and nothing is written here. Both of its except clauses are this row.",
}


def _name(node: ast.AST) -> str:
    """The last name of what is called or caught: ``open``, ``read_text``, ``OSError``."""
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _opens_to_read(call: ast.Call) -> bool:
    """Whether a call of the builtin ``open`` opens the file to read it (the default mode, ``r``, ``rb``...)."""
    mode = next((keyword.value for keyword in call.keywords if keyword.arg == "mode"), call.args[1] if len(call.args) > 1 else None)
    if not isinstance(mode, ast.Constant) or not isinstance(mode.value, str):
        return True
    return mode.value[:1] not in WRITE_MODES and "+" not in mode.value


def _reads(node: ast.AST) -> bool:
    """Whether the subtree opens or reads a file."""
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        if isinstance(call.func, ast.Name) and call.func.id == "open" and _opens_to_read(call):
            return True
        if isinstance(call.func, ast.Attribute) and call.func.attr in METHODS:
            return True
    return False


def _caught(handler: ast.ExceptHandler) -> set[str]:
    """The names a handler catches; an empty set for a bare ``except``."""
    if handler.type is None:
        return set()
    names: list[ast.AST] = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {_name(name) for name in names}


def _own(node: ast.AST) -> Iterator[ast.AST]:
    """Every node under ``node``, outside the functions and the classes defined in it: those are walked as theirs."""
    for child in ast.iter_child_nodes(node):
        yield child
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _own(child)


def _functions(tree: ast.AST) -> Iterator[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every ``(qualified name, function node)`` of the tree, a method under its class."""
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = next((parent for parent in classes if node in parent.body), None)
            yield f"{owner.name}.{node.name}" if owner else node.name, node


def lenient(tree: ast.AST) -> list[tuple[str, str]]:
    """Every ``(function, except clause)`` where a file read ends in a handler that keeps a default."""
    found: list[tuple[str, str]] = []
    for name, function in _functions(tree):
        for attempt in _own(function):
            if not isinstance(attempt, ast.Try) or not any(_reads(part) for part in attempt.body):
                continue
            for handler in attempt.handlers:
                caught = _caught(handler)
                if handler.type is not None and not caught & READ_ERRORS:
                    continue  # a missing file is a first run, and an error of another kind is not a file taken as empty
                if any(isinstance(part, ast.Raise) for part in _own(handler)):
                    continue
                found.append((name, ast.unparse(handler.type) if handler.type is not None else "(bare)"))
    return found


def census(root: Path = CHECKOUT) -> set[str]:
    """The lenient readers of ``src``, as ``module:function:except clause``."""
    found: set[str] = set()
    for path in sorted((root / "src").rglob("*.py")):
        relative = path.relative_to(root / "src").as_posix()
        if "__pycache__" in path.parts or relative == NOT_WALKED:
            continue  # skipped by name, before it is opened
        for function, clause in lenient(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            found.add(f"{relative}:{function}:{clause}")
    return found


def test_a_reader_that_takes_a_file_as_empty_is_on_the_list() -> None:
    """One that is not was written, or renamed, since the wave: read it through ``read_previous`` when its file keeps what no run reads again, or add its row with its reason."""
    assert census() - ALLOWED.keys() == set()


def test_a_row_of_the_list_names_a_reader_that_is_still_there() -> None:
    """A row whose reader was migrated, renamed or removed goes: the list says what the code does today."""
    assert ALLOWED.keys() - census() == set()


@pytest.mark.parametrize("key", sorted(ALLOWED))
def test_a_reason_names_the_class_of_its_reader(key: str) -> None:
    reason = ALLOWED[key]
    kind, said = reason.split(":", 1)
    assert kind in CLASSES and said.startswith(" "), reason


CONTROLS = [
    pytest.param("def a(p):\n    try:\n        return json.loads(p.read_text(encoding='utf-8'))\n    except (OSError, ValueError):\n        return {}\n", [("a", "(OSError, ValueError)")], id="the-read-of-a-path"),
    pytest.param("def a(p):\n    try:\n        with open(p, encoding='utf-8') as f:\n            return json.load(f)\n    except Exception:\n        return {}\n", [("a", "Exception")], id="the-builtin-and-a-handle"),
    pytest.param("def a(p):\n    try:\n        return open(p).read()\n    except:\n        return ''\n", [("a", "(bare)")], id="a-bare-except"),
    pytest.param("class C:\n    def m(self):\n        try:\n            return json.loads(self.path.read_text())\n        except Exception as e:\n            return {}\n", [("C.m", "Exception")], id="a-method-under-its-class"),
    pytest.param("def a(p):\n    def inner(q):\n        try:\n            return q.read_text()\n        except OSError:\n            return ''\n    return inner(p)\n", [("inner", "OSError")], id="a-nested-function-is-its-own"),
    pytest.param("def a(p):\n    try:\n        return json.loads(p.read_text(encoding='utf-8'))\n    except FileNotFoundError:\n        return {}\n", [], id="a-missing-file-is-a-first-run"),
    pytest.param("def a(p):\n    try:\n        return json.loads(p.read_text(encoding='utf-8'))\n    except (OSError, ValueError) as exc:\n        raise ETLError('no') from exc\n", [], id="a-handler-that-raises"),
    pytest.param("def a(p):\n    try:\n        with open(p, 'w', encoding='utf-8') as f:\n            f.write('[]')\n    except OSError:\n        return False\n", [], id="a-write-is-not-a-read"),
    pytest.param("def a(p):\n    try:\n        return json.loads(p.read_text(encoding='utf-8'))\n    except KeyError:\n        return {}\n", [], id="an-error-of-another-kind"),
    pytest.param("def a(text):\n    try:\n        return json.loads(text)\n    except ValueError:\n        return {}\n", [], id="no-file-is-read"),
]


@pytest.mark.parametrize(("code", "expected"), CONTROLS)
def test_the_walk_on_code_written_here(code: str, expected: list[tuple[str, str]]) -> None:
    assert lenient(ast.parse(code)) == expected
