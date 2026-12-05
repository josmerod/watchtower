"""Tests for the LiveBench leaderboard ETL (src/etl/benchmarks/livebench_etl.py).

All parsing tests run against fixture payloads captured from the real site —
no live network access.

The browser path (T-363) is tested with ``sync_playwright`` faked: no test touches the network or launches a browser, and
none reads or writes a real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import sys
import traceback
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.benchmarks import livebench_etl as etl
from src.etl.benchmarks.livebench_etl import (
    COST_KEY,
    _norm_category,
    parse_cost,
    parse_leaderboard,
    parse_score,
    run,
    save_json,
)

# Real DOM rows captured from https://livebench.ai/ (release 2026-06-25),
# trimmed to a representative subset. Column 0 is the row expander.
FIXTURE_ROWS = [
    ["", "MODEL", "OVERALL\n▼", "REASONING", "CODING", "AGENTIC CODING", "MATHEMATICS", "DATA ANALYSIS", "LANGUAGE", "INSTRUCTION FOLLOWING", "COST PER\nSUCCESSFUL\u00a0TASK"],
    ["▸", "Claude Fable 5 Max Effort", "83.0", "89.7", "86.0", "62.2", "96.0", "80.5", "90.7", "75.8", "$1.439"],
    ["▸", "GPT-5.6 Sol Max Effort", "81.0", "91.7", "83.9", "56.2", "96.2", "79.8", "87.7", "71.8", "$0.515"],
    ["▸", "GPT-5.5 Thinking xHigh Effort", "80.2", "89.7", "82.1", "54.0", "95.9", "81.6", "87.4", "70.7", "$0.435"],
]

FIXTURE_PAYLOAD = {"release": "2026-06-25", "rows": FIXTURE_ROWS}


class TestNormCategory:
    """Header normalization."""

    def test_plain_category(self):
        assert _norm_category("REASONING") == "reasoning"

    def test_multi_word_with_arrow_and_newline(self):
        assert _norm_category("OVERALL\n▼") == "overall"
        assert _norm_category("AGENTIC CODING") == "agentic_coding"

    def test_cost_header_multiline(self):
        assert _norm_category("COST PER\nSUCCESSFUL\u00a0TASK") == "cost_per_successful_task"

    def test_empty_header(self):
        assert _norm_category("") == ""
        assert _norm_category("  ") == ""


class TestParsers:
    """Score and cost cell parsing."""

    def test_parse_score_valid(self):
        assert parse_score("83.0") == 83.0
        assert parse_score(" 1,234 ") == 1234.0

    def test_parse_score_invalid(self):
        assert parse_score("—") is None
        assert parse_score(None) is None

    def test_parse_cost_dollar(self):
        assert parse_cost("$1.439") == 1.439

    def test_parse_cost_invalid(self):
        assert parse_cost("—") is None
        assert parse_cost(None) is None


class TestParseLeaderboard:
    """Fixture-payload parsing into the persisted schema."""

    @pytest.fixture
    def result(self):
        parsed = parse_leaderboard(FIXTURE_PAYLOAD)
        assert parsed is not None
        return parsed

    def test_metadata_fields(self, result):
        assert result["source"] == "livebench.ai"
        assert result["release"] == "2026-06-25"
        assert result["models_count"] == 3
        assert "fetched_at" in result

    def test_categories_exclude_model_and_cost(self, result):
        assert result["categories"] == ["overall", "reasoning", "coding", "agentic_coding", "mathematics", "data_analysis", "language", "instruction_following"]
        assert COST_KEY not in result["categories"]

    def test_model_scores(self, result):
        top = result["models"][0]
        assert top["rank"] == 1
        assert top["model"] == "Claude Fable 5 Max Effort"
        assert top["overall"] == 83.0
        assert top["agentic_coding"] == 62.2
        assert top[COST_KEY] == pytest.approx(1.439)

    def test_rows_without_overall_are_skipped(self):
        payload = {
            "release": "2026-06-25",
            "rows": [
                FIXTURE_ROWS[0],
                ["▸", "Broken Model", "", "50.0", "", "", "", "", "", "", ""],
                ["▸", "Good Model", "70.0", "50.0", "", "", "", "", "", "", "$0.1"],
            ],
        }
        parsed = parse_leaderboard(payload)
        assert parsed is not None
        assert parsed["models_count"] == 1
        assert parsed["models"][0]["model"] == "Good Model"

    def test_empty_payload_returns_none(self):
        assert parse_leaderboard({"release": None, "rows": []}) is None
        assert parse_leaderboard({"release": None, "rows": [FIXTURE_ROWS[0]]}) is None


class TestSaveAndRun:
    """File persistence and last-good behaviour."""

    def test_save_json_roundtrip(self, tmp_path, monkeypatch):
        from src.etl.benchmarks import livebench_etl

        monkeypatch.setattr(livebench_etl, "get_data_dir", lambda: tmp_path)
        data = parse_leaderboard(FIXTURE_PAYLOAD)
        out = save_json(data, "livebench_latest.json")
        assert out == tmp_path / "livebench_latest.json"
        loaded = json.loads(out.read_text(encoding="utf-8"))
        assert loaded["models_count"] == 3

    def test_run_failure_keeps_last_good(self, tmp_path, monkeypatch):
        """T-363: a run that fetched nothing raises instead of returning with exit code 0, and writes nothing."""
        from src.etl.benchmarks import livebench_etl

        monkeypatch.setattr(livebench_etl, "get_data_dir", lambda: tmp_path)
        sentinel = tmp_path / "livebench_latest.json"
        sentinel.write_text('{"models_count": 42}', encoding="utf-8")
        monkeypatch.setattr(livebench_etl, "fetch_livebench_data", lambda max_retries=3: None)
        with pytest.raises(RuntimeError, match="No LiveBench data fetched"):
            run()
        assert json.loads(sentinel.read_text(encoding="utf-8"))["models_count"] == 42
        assert [path.name for path in tmp_path.iterdir()] == ["livebench_latest.json"]  # nothing else was written

    def test_run_writes_one_copy_per_release(self, tmp_path, monkeypatch):
        """T-306: a copy named after the release, written once; the latest file follows every run."""
        from src.etl.benchmarks import livebench_etl

        monkeypatch.setattr(livebench_etl, "get_data_dir", lambda: tmp_path)
        monkeypatch.setattr(livebench_etl, "fetch_livebench_data", lambda max_retries=3: dict(FIXTURE_PAYLOAD))
        run()
        copy = tmp_path / "livebench_2026-06-25.json"
        assert copy.exists() and json.loads(copy.read_text(encoding="utf-8"))["release"] == "2026-06-25"
        first = copy.stat().st_mtime_ns
        run()
        assert copy.stat().st_mtime_ns == first  # not rewritten
        assert sorted(p.name for p in tmp_path.iterdir()) == ["livebench_2026-06-25.json", "livebench_latest.json"]

    def test_run_without_a_release_keeps_a_timestamped_copy(self, tmp_path, monkeypatch):
        """A run whose release the page did not say still leaves a copy, under the name the snapshot retention prunes."""
        from src.etl.benchmarks import livebench_etl
        from src.utils.snapshot_retention import parse_snapshot_filename

        monkeypatch.setattr(livebench_etl, "get_data_dir", lambda: tmp_path)
        monkeypatch.setattr(livebench_etl, "fetch_livebench_data", lambda max_retries=3: {"release": None, "rows": FIXTURE_ROWS})
        run()
        names = sorted(p.name for p in tmp_path.iterdir())
        assert "livebench_latest.json" in names
        stamped = next(name for name in names if name != "livebench_latest.json")
        assert stamped.startswith("livebench_20") and parse_snapshot_filename(stamped) is not None


# --- The browser path (T-363): fakes of what the ETL drives. ---
#
# Until T-363 the scraper rendered the page in the remote browser first, an old Chromium that timed out on it in two
# loads of five; one run in twenty came back empty, kept the previous files and exited 0, so the cycle said ``SUCCESS``.


ENDPOINT = "ws://browserless.test:3000"  # a fake browserless; nothing listens there
LAUNCH_ERROR = "Executable doesn't exist at /ms-playwright/chromium_headless_shell-1187/chrome-linux/headless_shell"  # a machine without the image's Chromium
NAVIGATION_TIMEOUT = "Page.goto: Timeout 60000ms exceeded."  # what 13 of the 32 navigations since 2026-12-03 raised
CSV_URL = "https://livebench.ai/data/20261106/table.csv"
RAW_CSV = "model,overall\nClaude Fable 5 Max Effort,83.0\n"
ROW_COUNT_JS = "document.querySelectorAll('table tr').length"  # what _wait_for_table polls
TABLE_WAIT_POLLS = 30  # _wait_for_table gives up after 30 s, polling once a second


class _FakeResponse:
    """A response of the page load: its address and its body, for the CSV the ETL captures."""

    def __init__(self, url: str, body: str = "") -> None:
        self.url, self._body = url, body

    def text(self) -> str:
        return self._body


class _FakeLoad:
    """A page load: what ``EXTRACT_JS`` reads in the page at each poll of the ETL, the last one repeating.

    ``None`` is a page without a table; a payload whose only row is the header is a table whose rows did not come.
    ``responses`` are those the load made, for the raw CSV.
    """

    def __init__(self, *states: dict[str, Any] | None, responses: tuple[_FakeResponse, ...] = ()) -> None:
        assert states
        self.states, self.responses = states, responses


class _FakePage:
    """What the site answers one navigation after another: ``answers``, the last one repeating.

    An answer is the exception the navigation raises, or a ``_FakeLoad``. ``polls`` counts the polls of the ETL in all,
    every navigation included.
    """

    def __init__(self, *answers: Exception | _FakeLoad) -> None:
        assert answers
        self.answers = list(answers)
        self.navigations, self.polls, self._polls_at_load = 0, 0, 0
        self.visits: list[dict[str, Any]] = []
        self.listeners: list[str] = []
        self.handler: Any = None

    def on(self, event: str, handler: Any) -> None:
        self.listeners.append(event)
        self.handler = handler

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> None:
        self.navigations += 1
        self.visits.append({"url": url, "wait_until": wait_until, "timeout": timeout})
        self._polls_at_load = self.polls
        answer = self._answer()
        if isinstance(answer, Exception):
            raise answer
        for response in answer.responses:
            if self.handler is not None:  # what the ETL did not listen for is not delivered
                self.handler(response)

    def evaluate(self, script: str) -> Any:
        """The two scripts the ETL runs: the count of the table's rows, and ``EXTRACT_JS``."""
        assert script in (ROW_COUNT_JS, etl.EXTRACT_JS), f"a script the fake does not know: {script[:80]}"
        load = self._answer()
        assert isinstance(load, _FakeLoad)
        held = load.states[min(self.polls - self._polls_at_load, len(load.states) - 1)]  # what the page holds at this poll of this load
        if script == ROW_COUNT_JS:
            self.polls += 1
            return len(held["rows"]) if held else 0
        return dict(held) if held else None

    def _answer(self) -> Exception | _FakeLoad:
        return self.answers[min(self.navigations, len(self.answers)) - 1]


class _FakeContext:
    def __init__(self, browser: _FakeBrowser, page: _FakePage, **options: Any) -> None:
        self.browser, self.page, self.options = browser, page, options

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.browser.contexts_closed += 1


class _FakeBrowser:
    """``p.chromium``: it launches unless ``launch_error`` is set, and answers over CDP unless ``remote_error`` is."""

    def __init__(self, page: _FakePage, launch_error: Exception | None = None, remote_error: Exception | None = None) -> None:
        self.page, self.launch_error, self.remote_error = page, launch_error, remote_error
        self.launches: list[bool] = []
        self.endpoints: list[str] = []
        self.contexts: list[dict[str, Any]] = []
        self.closes, self.contexts_closed = 0, 0

    def launch(self, headless: bool = False) -> _FakeBrowser:
        self.launches.append(headless)
        if self.launch_error is not None:
            raise self.launch_error
        return self

    def connect_over_cdp(self, endpoint: str) -> _FakeBrowser:
        self.endpoints.append(endpoint)
        if self.remote_error is not None:
            raise self.remote_error
        return self

    def new_context(self, **options: Any) -> _FakeContext:
        self.contexts.append(options)
        return _FakeContext(self, self.page, **options)

    def close(self) -> None:
        self.closes += 1


class _FakePlaywright:
    """``sync_playwright()`` as the ETL uses it."""

    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser = browser

    def __enter__(self) -> _FakePlaywright:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    @property
    def chromium(self) -> _FakeBrowser:
        return self.browser


class _FakeClock:
    """The ETL's ``time``: nothing waits, and every sleep moves the clock, so a wait that polls against ``time()`` ends."""

    def __init__(self) -> None:
        self.now = 1_700_000_000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


# --- Fixtures and helpers ---


@pytest.fixture(autouse=True)
def _no_remote_browser(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No browserless of this machine can leak into a test; the tests of the fallback set one of their own."""
    monkeypatch.delenv("BROWSERLESS_ENDPOINT", raising=False)
    yield


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sync_playwright`` refuses unless a test installs a fake of its own: no test launches a real browser."""

    def refused() -> None:
        raise AssertionError("The LiveBench tests never launch a browser")

    fake_module = type(sys)("playwright.sync_api")
    fake_module.sync_playwright = refused
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    """Every pause the ETL asks for is recorded, in order, without waiting."""
    clock = _FakeClock()
    monkeypatch.setattr(etl, "time", clock)
    return clock


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The project root the ETL writes under: ``tmp_path``, so that its ``data/benchmarks`` is a temporary one."""
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    return tmp_path


def _browser(monkeypatch: pytest.MonkeyPatch, page: _FakePage, **options: Any) -> _FakeBrowser:
    """Make ``sync_playwright()`` answer a browser that serves ``page``.

    The ETL imports it from ``playwright.sync_api`` when it scrapes, so the fake goes under that name in ``sys.modules``.
    """
    browser = _FakeBrowser(page, **options)
    fake_module = type(sys)("playwright.sync_api")
    fake_module.sync_playwright = lambda: _FakePlaywright(browser)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)
    return browser


def _folder(root: Path) -> Path:
    """Where the ETL writes under ``root``."""
    return root.joinpath("data", "benchmarks")


def _previous(root: Path) -> dict[str, bytes]:
    """A last good set of files under ``root``, as an earlier cycle left them; their bytes, to prove they stay."""
    folder = _folder(root)
    folder.mkdir(parents=True)
    kept: dict[str, bytes] = {}
    for name, content in (("livebench_latest.json", '{"models_count": 42}'), ("livebench_2026-06-25.json", '{"models_count": 41}'), ("livebench_scores.csv", "model,overall\na,1")):
        (folder / name).write_text(content, encoding="utf-8")
        kept[name] = (folder / name).read_bytes()
    return kept


def _assert_kept(root: Path, kept: dict[str, bytes]) -> None:
    """Every previous file is there byte for byte, and nothing else is: no new file, no temporary one."""
    for name, content in kept.items():
        assert _folder(root).joinpath(name).read_bytes() == content, name
    assert sorted(path.name for path in _folder(root).iterdir()) == sorted(kept)


def _logged(caplog: pytest.LogCaptureFixture, level: int | None = None) -> list[str]:
    """What the ETL logged during the test, at ``level`` or at any level, in order."""
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and (level is None or record.levelno == level)]


def _assert_endpoint_kept_out(caplog: pytest.LogCaptureFixture) -> None:
    """No record of the run quotes the remote browser's address, neither in its message nor in the exception it carries."""
    for record in caplog.records:
        assert ENDPOINT not in record.getMessage()
        if record.exc_info:
            assert ENDPOINT not in "".join(traceback.format_exception(*record.exc_info))


def _see_all(caplog: pytest.LogCaptureFixture) -> None:
    """Capture every record the ETL emits."""
    caplog.set_level(logging.DEBUG, logger=etl.logger.name)


# --- Which browser ---


class TestWhichBrowser:
    """The browser the ETL drives: the Chromium of the image first; the remote one only when it cannot launch."""

    @pytest.mark.parametrize("remote_configured", [False, True], ids=["no_remote_browser_configured", "a_remote_browser_configured"])
    def test_the_image_browser_is_launched_first_and_no_remote_one_is_asked(self, monkeypatch: pytest.MonkeyPatch, root: Path, remote_configured: bool) -> None:
        """The Chromium of the image as Playwright configures it, no user agent and no viewport: the configuration that loaded the
        page in production. The remote browser is not asked, configured or not."""
        if remote_configured:
            monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        page = _FakePage(_FakeLoad({"release": "2026-11-06", "rows": FIXTURE_ROWS}, responses=(_FakeResponse(CSV_URL, RAW_CSV),)))
        browser = _browser(monkeypatch, page)

        run()

        assert browser.launches == [True] and browser.endpoints == [] and browser.contexts == [{}]
        assert browser.closes == 1 and browser.contexts_closed == 1
        assert page.navigations == 1 and page.polls == 1 and page.listeners == ["response"]
        assert page.visits == [{"url": etl.LIVEBENCH_URL, "wait_until": "load", "timeout": etl.REQUEST_TIMEOUT * 1000}]
        saved = json.loads(_folder(root).joinpath("livebench_latest.json").read_text(encoding="utf-8"))
        assert saved["release"] == "2026-11-06" and saved["models_count"] == 3
        assert sorted(path.name for path in _folder(root).iterdir()) == ["livebench_2026-11-06.json", "livebench_latest.json", "livebench_scores.csv"]
        assert _folder(root).joinpath("livebench_scores.csv").read_text(encoding="utf-8") == RAW_CSV

    def test_the_remote_browser_comes_only_when_the_image_browser_cannot_launch(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """A machine without the image's Chromium: the remote browser, with the context the ETL always gave it, and never its address in the log."""
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        _see_all(caplog)
        page = _FakePage(_FakeLoad(FIXTURE_PAYLOAD))
        browser = _browser(monkeypatch, page, launch_error=PlaywrightError(LAUNCH_ERROR))

        assert etl.scrape_leaderboard() == {"release": "2026-06-25", "rows": FIXTURE_ROWS, "raw_csv": None}

        assert browser.launches == [True] and browser.endpoints == [ENDPOINT]
        assert browser.contexts == [{"viewport": {"width": 1920, "height": 1080}, "user_agent": SCRAPER_DEFAULT_USER_AGENT}]
        assert browser.closes == 1 and browser.contexts_closed == 1 and page.navigations == 1
        assert _logged(caplog, logging.WARNING) == [f"Could not launch the local browser (Error: {LAUNCH_ERROR}). Falling back to the remote one."]
        assert _logged(caplog, logging.ERROR) == []
        assert LAUNCH_ERROR in caplog.text  # the first line of the local error: it can only name an executable of this machine
        _assert_endpoint_kept_out(caplog)

    @pytest.mark.parametrize(("message", "named"), [(f"{LAUNCH_ERROR}\nLooks like Playwright was just installed or updated.", f"Error: {LAUNCH_ERROR}"), ("", "Error")], ids=["two_lines", "no_message"])
    def test_the_launch_warning_holds_the_first_line_of_the_local_error_and_no_more(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, message: str, named: str) -> None:
        """Playwright's message runs over several lines, and a failed run has no other trace of why the local browser did not open: the first line says what is missing."""
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        _see_all(caplog)
        browser = _browser(monkeypatch, _FakePage(_FakeLoad(FIXTURE_PAYLOAD)), launch_error=PlaywrightError(message))

        assert etl.scrape_leaderboard() is not None

        assert browser.endpoints == [ENDPOINT] and len(_logged(caplog, logging.WARNING)) == 1
        assert _logged(caplog, logging.WARNING)[0].startswith(f"Could not launch the local browser ({named})")
        assert "\n" not in "".join(_logged(caplog)) and "Looks like" not in caplog.text
        _assert_endpoint_kept_out(caplog)

    def test_without_the_variable_no_remote_browser_is_asked(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """No Chromium to launch and no ``BROWSERLESS_ENDPOINT``: no address is invented, and the attempt fails saying so."""
        _see_all(caplog)
        page = _FakePage(_FakeLoad(FIXTURE_PAYLOAD))
        browser = _browser(monkeypatch, page, launch_error=PlaywrightError(LAUNCH_ERROR))

        assert etl.scrape_leaderboard() is None

        assert browser.launches == [True] and browser.endpoints == [] and browser.contexts == []
        assert page.navigations == 0
        assert _logged(caplog) == [f"Could not launch the local browser (Error: {LAUNCH_ERROR}). BROWSERLESS_ENDPOINT is not set: no remote browser to fall back to.", "LiveBench scrape failed: Error"]
        _assert_endpoint_kept_out(caplog)

    def test_when_neither_browser_opens_the_attempt_fails_without_the_endpoint(self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """A Playwright message quotes the address it could not reach: the log holds the local error and the type of the remote one alone."""
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        _see_all(caplog)
        remote_error = PlaywrightTimeoutError(f"connect_over_cdp: Timeout 30000ms exceeded.\nCall log:\n  - <websocket> connecting to {ENDPOINT}")
        page = _FakePage(_FakeLoad(FIXTURE_PAYLOAD))
        browser = _browser(monkeypatch, page, launch_error=PlaywrightError(LAUNCH_ERROR), remote_error=remote_error)

        assert etl.scrape_leaderboard() is None

        assert browser.launches == [True] and browser.endpoints == [ENDPOINT] and browser.contexts == []
        assert page.navigations == 0
        assert _logged(caplog) == [f"Could not launch the local browser (Error: {LAUNCH_ERROR}). Falling back to the remote one.", "LiveBench scrape failed: TimeoutError"]
        assert LAUNCH_ERROR in caplog.text and "Timeout 30000ms" not in caplog.text
        _assert_endpoint_kept_out(caplog)


# --- The attempts ---


class TestAttempts:
    """The three attempts of ``fetch_livebench_data`` and the wait for the table, kept as they were."""

    def test_a_failed_navigation_costs_one_attempt_and_the_next_one_is_taken(self, monkeypatch: pytest.MonkeyPatch, _no_wait: _FakeClock) -> None:
        """What 13 of the 32 production navigations met: the attempt fails, its browser is released, and after the first delay
        the ETL navigates again."""
        page = _FakePage(PlaywrightTimeoutError(NAVIGATION_TIMEOUT), _FakeLoad(FIXTURE_PAYLOAD))
        browser = _browser(monkeypatch, page)

        assert etl.fetch_livebench_data() == {"release": "2026-06-25", "rows": FIXTURE_ROWS, "raw_csv": None}

        assert page.navigations == 2 and _no_wait.sleeps == [etl.RETRY_DELAYS[0]]
        assert browser.launches == [True, True] and browser.closes == 2 and browser.contexts_closed == 2
        assert [visit["url"] for visit in page.visits] == [etl.LIVEBENCH_URL] * 2

    def test_the_rows_are_waited_for(self, monkeypatch: pytest.MonkeyPatch, _no_wait: _FakeClock) -> None:
        """The page loads before its table has the rows: the ETL polls until they are in, once a second, and then reads them."""
        page = _FakePage(_FakeLoad(None, None, FIXTURE_PAYLOAD))
        _browser(monkeypatch, page)

        assert etl.fetch_livebench_data() == {"release": "2026-06-25", "rows": FIXTURE_ROWS, "raw_csv": None}

        assert page.navigations == 1 and page.polls == 3 and _no_wait.sleeps == [1, 1]

    @pytest.mark.parametrize(
        ("held", "attempts"),
        [(None, 3), ({"release": None, "rows": FIXTURE_ROWS[0:1]}, 1)],
        ids=["no_table", "a_table_with_its_header_alone"],
    )
    def test_a_page_whose_rows_never_come_yields_no_data(self, monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: _FakeClock, held: dict[str, Any] | None, attempts: int) -> None:
        """The page loads but yields nothing usable: no table, or a table that never gets past its header. The whole wait
        goes by in each attempt, and the run fails loudly instead of saving a leaderboard without models."""
        page = _FakePage(_FakeLoad(held))
        _browser(monkeypatch, page)

        with pytest.raises(RuntimeError, match="No LiveBench data fetched"):
            run()

        assert page.navigations == attempts and page.polls == TABLE_WAIT_POLLS * attempts
        assert _no_wait.sleeps.count(1) == TABLE_WAIT_POLLS * attempts
        assert [seconds for seconds in _no_wait.sleeps if seconds != 1] == list(etl.RETRY_DELAYS[: attempts - 1])
        assert not (root / "data").exists()  # nothing was written


# --- The run, through the browser ---


class TestRunThroughTheBrowser:
    """``run()`` on the browser path: what a run without data does with the previous files."""

    def test_three_failed_navigations_fail_the_run_and_keep_the_previous_files(self, monkeypatch: pytest.MonkeyPatch, root: Path, _no_wait: _FakeClock, caplog: pytest.LogCaptureFixture) -> None:
        """The runs of 2026-12-03 on: the remote browser navigates, and navigates again, and the page never loads. Until T-363
        the run ended with a warning and exit code 0."""
        kept = _previous(root)
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        _see_all(caplog)
        page = _FakePage(PlaywrightTimeoutError(NAVIGATION_TIMEOUT))
        browser = _browser(monkeypatch, page, launch_error=PlaywrightError(LAUNCH_ERROR))

        with pytest.raises(RuntimeError) as caught:
            run()

        assert str(caught.value) == "No LiveBench data fetched: nothing was saved and the previous files are kept"
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert page.navigations == 3 and page.polls == 0 and _no_wait.sleeps == [5, 15]
        assert browser.endpoints == [ENDPOINT] * 3 and browser.closes == 3 and browser.contexts_closed == 3
        _assert_kept(root, kept)
        assert _logged(caplog, logging.ERROR) == ["LiveBench scrape failed: TimeoutError"] * 3 + [etl.NO_DATA_MESSAGE]  # the common log closes the failed run by itself
        _assert_endpoint_kept_out(caplog)


class TestRelease:
    """Where the release comes from (T-306)."""

    def test_the_page_text_is_read_under_the_word_release(self):
        from src.etl.benchmarks.livebench_etl import EXTRACT_JS

        assert r"/RELEASE\s+(\d{4}-\d{2}-\d{2})/i" in EXTRACT_JS
        assert "Showing LiveBench" not in EXTRACT_JS  # what the page stopped printing

    def test_the_data_folder_names_the_release(self):
        from src.etl.benchmarks.livebench_etl import release_from_url

        assert release_from_url("https://livebench.ai/data/20261106/table.csv?v=1796176237") == "2026-11-06"
        assert release_from_url("https://livebench.ai/data/20261106/cost.csv") == "2026-11-06"
        assert release_from_url("https://livebench.ai/data/table_2025-04-02.csv") is None
        assert release_from_url("") is None and release_from_url(None) is None

    def test_a_run_without_the_header_takes_the_release_from_the_data_url(self, monkeypatch):
        """The page said no release in its text: the data folder of the CSV it loaded names it."""
        import sys

        from src.etl.benchmarks import livebench_etl

        class Response:
            def __init__(self, url, body=""):
                self.url, self._body = url, body

            def text(self):
                return self._body

        class Page:
            handler = None

            def on(self, _event, handler):
                Page.handler = handler

            def goto(self, *_args, **_kwargs):
                Page.handler(Response("https://livebench.ai/data/20261106/table.csv", "model,overall\na,1"))

            def evaluate(self, _js):
                return {"release": None, "rows": FIXTURE_ROWS}

        class Context:
            def new_page(self):
                return Page()

            def close(self):
                pass

        class Browser:
            def new_context(self, **_kwargs):
                return Context()

            def close(self):
                pass

        class Playwright:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            class chromium:
                @staticmethod
                def launch(**_kwargs):  # the image's browser, which the ETL launches first since T-363
                    return Browser()

                @staticmethod
                def connect_over_cdp(_endpoint):
                    return Browser()

        fake_module = type(sys)("playwright.sync_api")
        fake_module.sync_playwright = Playwright
        monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_module)

        payload = livebench_etl.scrape_leaderboard()
        assert payload["release"] == "2026-11-06"
        assert payload["raw_csv"].startswith("model,")
