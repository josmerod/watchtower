"""The error lines of 4chan, Cine, Benchmarks, Ayudas, Metrics, ArXiv, Technology Radar and Digest name the TYPE of a failed request and never its message (T-410, point 4).

Read as in ``test_log_types_alerts``: every handler is made to fail twice, with a request error and with a local
error, and both sides are read, what the module's logger wrote (``caplog``) and what the handler returned. The
first names the type and holds neither the address nor the key; the second keeps its message.

Four kinds of handler are here. The loaders of a tab ask a collaborator (``fourchan_repo``, ``sessions_repo``,
``metrics_manager``): it is replaced by one whose every method raises. The handlers that catch only a class of
their own (``except RepositoryError``, ``except (OSError, ValueError)``) are met with a failure of that class
that carries the request error's message, as ``BaseRepository.get`` wraps what its read raised. The lines that
printed a traceback (``logger.exception``) keep their words and carry the frames of ``error_frames``. A line at
WARNING or at DEBUG stays at its level.

The callbacks are called the way the browser calls them, POST /_dash-update-component on a bare Dash app through
Flask's test client. Fixtures only: nothing under data/ is read or written (the manager of Metrics scans, and the
digest file is written, under the directory of the test), and the address of the request error is built from a
host that resolves to nothing and a key that was made up for these tests.
"""

import logging
import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dash import html

from src.repositories import RepositoryError
from src.web.dashboard.components import arxiv_research_tab, benchmarks_tab, cinema_tab, digest_tab, fourchan_tab, metrics_tab, spanish_public_aid_tab, tech_radar_tab
from Tests.web.dashboard import log_types_support as say


# --- 4chan: the loader, the table of a board, the tab and its global search ---


FOURCHAN = [
    say.direct("fourchan:93", fourchan_tab, fourchan_tab.load_4chan_data, broken=("fourchan_repo",), log=True),
    say.direct("fourchan:334", fourchan_tab, lambda: fourchan_tab.create_board_table("g", [{"subject": "s"}]), names=("_activity_score",), log=True, page=True),
    say.direct("fourchan:441", fourchan_tab, fourchan_tab.render_fourchan_tab, names=("load_4chan_data",), log=True, page=True),
    say.fired("fourchan:499", fourchan_tab, fourchan_tab.register_fourchan_callbacks, "4chan-global-results.children", {"4chan-global-search.value": "g"}, names=("load_4chan_data",), log=True, page=True),
]


# --- Cine: the two loaders, which catch the error of a repository only, and the list ---


# The answer of the browser to a filter of the list, as the test of the tab sends it.
CINEMA_ANSWER = {"cinema-day.active_tab": "2026-11-28", "cinema-cinema-filter.value": "all", "cinema-version-filter.value": "all", "cinema-window.value": "soon", "cinema-releases.value": False}

CINEMA = [
    say.direct("cinema:156", cinema_tab, cinema_tab.load_sessions, broken=("sessions_repo",), as_type=RepositoryError, level=logging.WARNING, log=True),
    say.direct("cinema:165", cinema_tab, cinema_tab.load_status, broken=("status_repo",), as_type=RepositoryError, level=logging.WARNING, log=True),
    say.fired("cinema:778", cinema_tab, cinema_tab.register_cinema_callbacks, "cinema-results.children", CINEMA_ANSWER, names=("load_sessions",), frames=True, page=True),
]


# --- Benchmarks: the file that cannot be read, and the ranking ---


BENCHMARKS = [
    say.direct("benchmarks:367", benchmarks_tab, lambda: benchmarks_tab._load_json_file(benchmarks_tab.LEADERBOARD_FILE), names=("read_text",), as_type=OSError, level=logging.WARNING, log=True),
    say.fired("benchmarks:1334", benchmarks_tab, benchmarks_tab.register_benchmarks_callbacks, f"{benchmarks_tab.LEADERBOARD_BODY_ID}.children", {f"{benchmarks_tab.LEADERBOARD_SEARCH_ID}.value": "gpt"}, names=("_load_leaderboard",), page=True),
]


# --- Ayudas: the status of a file, the tab and its list ---


def a_portal_that_cannot_even_be_asked(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """One portal only, and asking whether its file is there already fails: nothing is read."""
    key = next(iter(spanish_public_aid_tab.AID_REPOSITORIES))
    monkeypatch.setattr(spanish_public_aid_tab, "AID_REPOSITORIES", {key: say.Broken(error)})


SPANISH_AID = [
    say.direct("spanish_aid:132", spanish_public_aid_tab, spanish_public_aid_tab.load_aid_records, fail=a_portal_that_cannot_even_be_asked, level=logging.WARNING, log=True, page=True),
    say.direct("spanish_aid:607", spanish_public_aid_tab, spanish_public_aid_tab.render_spanish_public_aid_tab, names=("load_aid_records",), frames=True, page=True),
    say.fired("spanish_aid:683", spanish_public_aid_tab, spanish_public_aid_tab.register_spanish_aid_callbacks, f"{spanish_public_aid_tab.RESULTS_ID}.children", {f"{spanish_public_aid_tab.SEARCH_ID}.value": "go"}, names=("load_aid_records",), frames=True, page=True),
]


# --- Metrics: the load, a summary that cannot be opened, the charts and the details of a row ---

NOW = datetime(2026, 1, 1, tzinfo=UTC)
RECENT = int(NOW.timestamp()) * 1_000_000_000  # a summary written that very second: within the window of seven days
A_ROW = {"row": 0, "column": 0, "row_id": "a_source"}  # the cell the browser reports as active


def a_manager_whose_files_cannot_be_built(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """A manager of its own, scanning the directory of the test, whose build fails."""
    monkeypatch.setattr(metrics_tab, "metrics_manager", metrics_tab.MetricsManager())
    monkeypatch.setattr(metrics_tab, "DATA_DIR", str(workdir))
    monkeypatch.setattr(metrics_tab.metrics_manager, "_build", say.refuse(error))


def a_summary_that_cannot_be_opened(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """Opening a file fails: ``open`` becomes a global of the module, which shadows the built-in there and only there."""
    monkeypatch.setattr(metrics_tab, "open", say.refuse(error), raising=False)


METRICS = [
    say.direct("metrics:206", metrics_tab, lambda: metrics_tab.metrics_manager.load_data(True), fail=a_manager_whose_files_cannot_be_built, log=True),
    say.direct("metrics:368", metrics_tab, lambda: metrics_tab.MetricsManager()._load_recent_history((("run_summary_1.json", RECENT, 10),), NOW), fail=a_summary_that_cannot_be_opened, level=logging.DEBUG, log=True),
    say.fired("metrics:737", metrics_tab, metrics_tab.register_metrics_callbacks, "metrics-time-series-chart.figure", {"metrics-update-interval.n_intervals": 1}, broken=("metrics_manager",), log=True, page=True),
    say.fired("metrics:761", metrics_tab, metrics_tab.register_metrics_callbacks, "error-details.children", {"metrics-table.active_cell": A_ROW}, names=("_error_details_for",), log=True),
]


# --- ArXiv: the category controller ---


ARXIV_TAB = f"{arxiv_research_tab.ARXIV_TAB_ID_PREFIX}{arxiv_research_tab._arxiv_source_keys()[0]}"

ARXIV = [
    say.fired("arxiv:401", arxiv_research_tab, arxiv_research_tab.register_arxiv_callbacks, f"{arxiv_research_tab.ARXIV_CONTENT_ID}.children", {f"{arxiv_research_tab.ARXIV_TABS_ID}.active_tab": ARXIV_TAB, f"{arxiv_research_tab.ARXIV_SEARCH_ID}.value": "term"}, changed=f"{arxiv_research_tab.ARXIV_SEARCH_ID}.value", names=("create_arxiv_category_tab_content",), log=True, page=True),
]


# --- Technology Radar: its controller ---


# A refresh button as the tab draws it, not clicked: the ALL input of the controller is the list of every one of them.
REFRESH_BUTTON = {"tab": "main", "type": "tech-radar-refresh"}
TECH_RADAR_ASK = [
    say.entry("tech-radar-search", "value", "go"),
    [say.entry(REFRESH_BUTTON, "n_clicks", None)],
    say.entry("tech-radar-source-filter", "value", "all"),
    say.entry("tech-radar-category-filter", "value", "all"),
]

TECH_RADAR = [
    say.fired("tech_radar:1481", tech_radar_tab, tech_radar_tab.register_tech_radar_callbacks, "tech-radar-unified-feed.children", changed="tech-radar-search.value", inputs=TECH_RADAR_ASK, through="tech-radar-search", names=("_load_all_source_data",), log=True, page=True),
]


# --- Digest: the file that cannot be read, and the refresh ---


DIGEST_REFRESH = {"tab": "main", "type": "digest-refresh"}  # a refresh button as the tab draws it


def a_digest_file_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, error: BaseException, workdir: Path | None) -> None:
    """The digest file is there, under the directory of the test, and reading it fails."""
    digest_file = workdir / "data" / digest_tab.DATA_FILE
    digest_file.parent.mkdir(parents=True)
    digest_file.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(digest_tab, "get_project_root", lambda: workdir)
    monkeypatch.setattr(digest_tab, "read_text", say.refuse(error))


DIGEST = [
    say.direct("digest:50", digest_tab, digest_tab._load_digest, fail=a_digest_file_that_cannot_be_read, as_type=OSError, level=logging.WARNING, log=True),
    # The only Input is the refresh button, an ALL one: the request carries the list of every button, the one clicked.
    say.fired("digest:348", digest_tab, digest_tab.register_digest_callbacks, "digest-content.children", changed=f"{say.sid(DIGEST_REFRESH)}.n_clicks", inputs=[[say.entry(DIGEST_REFRESH, "n_clicks", 1)]], names=("_load_digest",), log=True, page=True),
]

CASES = [*FOURCHAN, *CINEMA, *BENCHMARKS, *SPANISH_AID, *METRICS, *ARXIV, *TECH_RADAR, *DIGEST]


@pytest.mark.parametrize("kind", say.KINDS)
@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_the_line_names_the_type_and_never_the_address(case: say.Case, kind: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    say.check(case, kind, monkeypatch, caplog, capsys, tmp_path)


def test_the_check_sees_a_handler_of_one_class_that_still_quotes_the_error(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    """The control of the failures of a class of the handler's own: a handler that quotes the error fails the check, both kinds."""
    module = types.ModuleType("a_tab_that_catches_one_class")
    logger = logging.getLogger(module.__name__)

    def handler(error: Exception):
        try:
            raise error
        except RepositoryError as exc:
            logger.warning("Cine: could not load the sessions: %s", exc)
            return html.Div(str(exc))

    said, _ = say.what_was_said(module, lambda: handler(say.failure_of("request", RepositoryError)), caplog, capsys)
    assert any("Max retries exceeded" in text for text in said.returned)  # the page was read
    with pytest.raises(AssertionError, match="the address of the request is in"):
        say.assert_named(said, "request", as_type=RepositoryError, log=True, page=True, level=logging.WARNING)

    said, _ = say.what_was_said(module, lambda: handler(say.failure_of("local", RepositoryError)), caplog, capsys)
    with pytest.raises(AssertionError, match="the page does not name the type"):
        say.assert_named(said, "local", as_type=RepositoryError, page=True, level=logging.WARNING)
    with pytest.raises(AssertionError, match="the log does not name the type at WARNING"):
        say.assert_named(said, "local", as_type=RepositoryError, log=True, level=logging.WARNING)
