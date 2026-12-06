"""BridgeBench (T-047): the leaderboard of V3 read from the recorded page, and every way a run can end.

The page is ``Tests/etl/fixtures/bridgebench_leaderboard.html``, a trimmed copy of what the plain GET of
``https://www.bridgebench.ai/leaderboard`` returned on 2026-12-01 (five of the 30 rows, real class names).

The tests never touch the network (``requests.get`` is faked, or refused) and never launch a browser
(``sync_playwright`` is faked, or refused); they read no real ``data/``: the project root is ``tmp_path``.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from src.constants.etl import SCRAPER_BRANDED_USER_AGENT
from src.etl.benchmarks import bridgebench_etl as etl
from src.services.data_loader import BENCHMARKS_SOURCES_CONFIG
from src.watchers.data_freshness_watcher import newest_item_epoch
from src.web.dashboard.components import benchmarks_tab as tab

FIXTURE = Path(__file__).parent / "fixtures" / "bridgebench_leaderboard.html"
ENDPOINT = "ws://browserless.test:3000"  # a fake browserless; nothing listens there
CHALLENGE_PAGE = "<!doctype html><html><head><title>Just a moment...</title></head><body><div id='challenge-stage'></div></body></html>"
EMPTY_LIST_PAGE = '<!doctype html><html><body><div role="tabpanel" id="leaderboard-panel"><p role="status">0 models shown</p><ol aria-label="Ranked by Overall"></ol></div></body></html>'
FIRST_ROW_RATINGS = {"reasoning": 920, "frontend": 950, "backend": 900, "one_shot": 830, "security": 650, "trustworthiness": 900, "efficiency": 870, "speed": 380, "cost": 440}
READ_AT = "2026-12-01T12:00:00+00:00"


def _page() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _page_without_first_row_ratings() -> str:
    """The fixture with the ratings block of the first row removed (the block that carries the ``Ratings:`` label)."""
    html = _page()
    start = html.index('<span role="img" aria-label="Ratings:')
    end = html.index('<span class="hidden text-right text-body tabular-nums text-ash lg:block">$4 / $20</span>', start)
    return html[:start] + html[end:]


def _texts(component: Any) -> list[str]:
    """Every string a Dash component tree shows."""
    if isinstance(component, (str, int, float)):
        return [str(component)]
    if isinstance(component, dict):
        return []
    if isinstance(component, (list, tuple)):
        return [text for item in component for text in _texts(item)]
    children = getattr(component, "children", None)
    return _texts(children) if children is not None else []


# --- Fakes of what the ETL drives: ``requests`` and a browser reached over CDP. ---


class _FakeResponse:
    def __init__(self, text: str, status: int = 200) -> None:
        self.status_code, self.text, self.content = status, text, text.encode("utf-8")


class _FakePage:
    """The leaderboard page as a browser hands it over: a navigation that may fail or hang, then the DOM."""

    def __init__(self, html: str, rows: int | None = None, error: Exception | None = None) -> None:
        self._html, self.rows, self.error = html, rows, error  # rows None: as many as the DOM holds
        self.visited: list[dict[str, Any]] = []
        self.scripts: list[str] = []

    def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None) -> _FakeResponse:
        self.visited.append({"url": url, "wait_until": wait_until, "timeout": timeout})
        if self.error:
            raise self.error
        return _FakeResponse(self._html)

    def evaluate(self, script: str) -> int:
        self.scripts.append(script)
        return self.rows if self.rows is not None else self._html.count('<li data-elo="')

    def content(self) -> str:
        return self._html


class _FakeContext:
    def __init__(self, page: _FakePage, **options: Any) -> None:
        self.page, self.options, self.closed = page, options, False

    def new_page(self) -> _FakePage:
        return self.page

    def close(self) -> None:
        self.closed = True


class _FakeBrowser:
    """What ``p.chromium.connect_over_cdp(endpoint)`` answers, unless ``error`` is set."""

    def __init__(self, page: _FakePage, error: Exception | None = None) -> None:
        self.page, self.error, self.endpoints, self.context, self.closed = page, error, [], None, False

    @property
    def chromium(self) -> "_FakeBrowser":
        return self

    def connect_over_cdp(self, endpoint: str) -> "_FakeBrowser":
        self.endpoints.append(endpoint)
        if self.error:
            raise self.error
        return self

    def new_context(self, **options: Any) -> _FakeContext:
        self.context = _FakeContext(self.page, **options)
        return self.context

    def close(self) -> None:
        self.closed = True


class _FakePlaywright:
    """``sync_playwright()`` as the ETL uses it."""

    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser, self.exited = browser, False

    def __enter__(self) -> "_FakePlaywright":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.exited = True

    @property
    def chromium(self) -> _FakeBrowser:
        return self.browser


def _render(monkeypatch: pytest.MonkeyPatch, page: _FakePage, error: Exception | None = None) -> _FakeBrowser:
    """Make ``BROWSERLESS_ENDPOINT`` point at a fake browser that serves ``page``."""
    monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
    browser = _FakeBrowser(page, error)
    monkeypatch.setattr(etl, "sync_playwright", lambda: _FakePlaywright(browser))
    return browser


def _serve(monkeypatch: pytest.MonkeyPatch, *answers: _FakeResponse | Exception) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer with ``answers`` in order (the last one repeats); returns the calls."""
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> _FakeResponse:
        calls.append({"url": url, **kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


def _previous(root: Path) -> dict[str, bytes]:
    """A last good set of files under ``root``, as the ETL of an earlier cycle left it; its bytes, to prove they stay."""
    folder = root / "data" / "benchmarks"
    folder.mkdir(parents=True)
    kept: dict[str, bytes] = {}
    for name in etl.FILE_NAMES.values():
        (folder / name).write_text(json.dumps({"source": "previous run", "models": [{"rank": 1, "model": "Model of last month"}]}), encoding="utf-8")
        kept[name] = (folder / name).read_bytes()
    return kept


def _assert_kept(root: Path, kept: dict[str, bytes]) -> None:
    folder = root / "data" / "benchmarks"
    for name, content in kept.items():
        assert (folder / name).read_bytes() == content, name
    assert sorted(path.name for path in folder.iterdir()) == sorted(kept), "no temporary file is left behind"


def _written(root: Path, name: str) -> dict[str, Any]:
    return json.loads((root / "data" / "benchmarks" / name).read_text(encoding="utf-8"))


def _build() -> dict[str, dict[str, Any]]:
    return etl.build_files(etl.parse_leaderboard(_page()), generated_at=READ_AT, prices_checked="Oct 14, 2026", read_via="http")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The BridgeBench tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)
    monkeypatch.setattr(requests, "post", refused)


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused() -> None:
        raise AssertionError("The BridgeBench tests never launch a browser")

    monkeypatch.setattr(etl, "sync_playwright", refused)


@pytest.fixture(autouse=True)
def _no_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BROWSERLESS_ENDPOINT", raising=False)


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the pauses of the row poll instead of waiting them out."""
    sleeps: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", sleeps.append)
    return sleeps


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The project root the ETL writes under: ``tmp_path``."""
    monkeypatch.setattr(etl, "get_project_root", lambda: tmp_path)
    return tmp_path


class TestParseLeaderboard:
    """The mapping of the recorded page: one record per ``<li data-elo>`` row of the list."""

    @pytest.fixture
    def models(self) -> list[dict[str, Any]]:
        return etl.parse_leaderboard(_page())

    def test_one_record_per_row_in_the_order_of_the_page(self, models: list[dict[str, Any]]) -> None:
        """Ranks 4 and 5 are printed lighter by the site (``font-medium``): the name is read all the same."""
        assert [(model["rank"], model["model"], model["overall"]) for model in models] == [
            (1, "Claude Opus 5.5", 760),
            (2, "GPT-6 Astra", 728),
            (3, "Claude Fable 5.1", 689),
            (4, "Claude Sonnet 5.5", 647),
            (5, "GPT-6.1 Sol", 646),
        ]

    def test_the_first_row_whole(self, models: list[dict[str, Any]]) -> None:
        first = models[0]
        assert first["vendor"] == "Anthropic"  # the vendor alone: small screens append the price inside the same span
        assert first["slug"] == "claude-opus-5-5"
        assert first["url"] == "https://www.bridgebench.ai/leaderboard/claude-opus-5-5"
        assert {axis: first[axis] for axis in etl.AXES} == FIRST_ROW_RATINGS
        assert (first["price"], first["context"]) == ("$4 / $20", "1M")

    def test_the_nine_ratings_and_the_rest_of_every_row(self, models: list[dict[str, Any]]) -> None:
        assert [model["vendor"] for model in models] == ["Anthropic", "OpenAI", "Anthropic", "Anthropic", "OpenAI"]
        assert [model["security"] for model in models] == [650, 750, 850, 200, 200]
        assert [model["reasoning"] for model in models] == [920, 840, 860, 880, 800]
        assert [model["speed"] for model in models] == [380, 500, 300, 260, 370]
        assert [model["cost"] for model in models] == [440, 360, 110, 580, 760]
        assert [model["price"] for model in models] == ["$4 / $20", "$10 / $50", "$10 / $50", "$2 / $10", "$2 / $10"]
        assert [model["context"] for model in models] == ["1M", "1.05M", "1M", "1M", "1.05M"]

    def test_the_ratings_are_also_read_from_the_scored_spans(self) -> None:
        """Without the ``Ratings:`` label the nine values are still in the spans that carry ``data-score``."""
        html = re.sub(r'aria-label="Ratings:[^"]*"', 'aria-label="Profile"', _page())
        assert {axis: etl.parse_leaderboard(html)[0][axis] for axis in etl.AXES} == FIRST_ROW_RATINGS

    def test_a_row_without_ratings_keeps_its_other_fields(self) -> None:
        models = etl.parse_leaderboard(_page_without_first_row_ratings())
        assert models[0]["model"] == "Claude Opus 5.5" and models[0]["overall"] == 760 and models[0]["price"] == "$4 / $20"
        assert not set(etl.AXES) & set(models[0]), "a missing rating is an absent key, never None: the tab prints None as text"
        assert models[1]["security"] == 750

    def test_a_rating_the_site_adds_is_kept_under_its_own_name(self) -> None:
        html = _page().replace('Speed 380, Cost 440"', 'Speed 380, Cost 440, Novelty 500"')
        assert etl.parse_leaderboard(html)[0]["novelty"] == 500

    def test_the_rank_falls_back_to_the_position_when_the_cell_is_missing(self) -> None:
        html = re.sub(r'<span class="font-mono text-subheading[^"]*">\d+</span>', "", _page())
        assert [model["rank"] for model in etl.parse_leaderboard(html)] == [1, 2, 3, 4, 5]

    def test_a_link_to_a_model_outside_the_list_is_not_a_model(self, models: list[dict[str, Any]]) -> None:
        assert len(models) == 5  # the sidebar link to Claude Opus 5.5 is outside every row
        assert [model["model"] for model in models].count("Claude Opus 5.5") == 1

    def test_a_row_without_a_name_is_dropped(self) -> None:
        assert etl.parse_leaderboard('<li data-elo="700"><a href="/leaderboard/x"><span class="font-mono">9</span><span class="text-heading-sm">700</span></a></li>') == []

    def test_a_page_without_rows_gives_no_model(self) -> None:
        assert etl.parse_leaderboard(CHALLENGE_PAGE) == []
        assert etl.parse_leaderboard(EMPTY_LIST_PAGE) == []
        assert etl.parse_leaderboard("") == []
        assert etl.parse_leaderboard(_page().replace("<li data-elo=", "<li data-rating=")) == []

    def test_how_many_models_the_page_says_it_shows(self) -> None:
        assert etl.models_shown(_page()) == 5
        assert etl.models_shown(EMPTY_LIST_PAGE) == 0
        assert etl.models_shown(CHALLENGE_PAGE) is None

    def test_when_the_prices_were_checked(self) -> None:
        assert etl.prices_checked_on(_page()) == "Oct 14, 2026"
        assert etl.prices_checked_on(CHALLENGE_PAGE) is None


class TestBuildFiles:
    """The three files the tab reads, built from the records."""

    @pytest.fixture
    def files(self) -> dict[str, dict[str, Any]]:
        return _build()

    def test_the_overall_file_keeps_the_order_of_the_page(self, files: dict[str, dict[str, Any]]) -> None:
        overall = files["overall"]
        assert overall["count"] == 5
        assert [model["rank"] for model in overall["models"]] == [1, 2, 3, 4, 5]
        assert overall["models"][0]["model"] == "Claude Opus 5.5" and overall["models"][0]["overall"] == 760
        assert overall["source_url"] == etl.LEADERBOARD_URL and overall["read_via"] == "http"
        assert overall["prices_checked"] == "Oct 14, 2026"
        assert overall["generated_at"] == overall["fetched_at"] == READ_AT
        assert {model["generated_at"] for model in overall["models"]} == {READ_AT}

    def test_the_category_files_rank_their_axis(self, files: dict[str, dict[str, Any]]) -> None:
        assert [(model["rank"], model["model"], model["score"]) for model in files["security"]["models"]] == [
            (1, "Claude Fable 5.1", 850),
            (2, "GPT-6 Astra", 750),
            (3, "Claude Opus 5.5", 650),
            (4, "Claude Sonnet 5.5", 200),
            (5, "GPT-6.1 Sol", 200),
        ]
        assert [model["score"] for model in files["reasoning"]["models"]] == [920, 880, 860, 840, 800]
        assert files["security"]["count"] == 5 and files["security"]["axis"] == "security"

    def test_a_model_without_the_rating_is_out_of_that_category(self) -> None:
        files = etl.build_files(etl.parse_leaderboard(_page_without_first_row_ratings()), generated_at=READ_AT, prices_checked=None, read_via="browserless")
        assert "Claude Opus 5.5" not in [model["model"] for model in files["security"]["models"]]
        assert files["security"]["count"] == 4
        assert files["overall"]["count"] == 5

    def test_every_file_is_dated_by_its_models_for_the_freshness_watcher(self, tmp_path: Path, files: dict[str, dict[str, Any]]) -> None:
        """``newest_item_epoch`` reads the first list of a file: it must be the models, and in the overall file each is dated by ``generated_at``."""
        for category, payload in files.items():
            path = tmp_path / etl.FILE_NAMES[category]
            path.write_text(json.dumps(payload), encoding="utf-8")
            assert next(key for key, value in payload.items() if isinstance(value, list)) == "models", category
        assert newest_item_epoch(tmp_path / "bridgebench_overall.json", "generated_at") == datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp()


class TestTheTabReadsTheFiles:
    """The names of the file are the ones the Benchmarks tab reads (``benchmarks_tab.py``), asserted against its code."""

    def test_the_file_names_are_the_tab_s_and_the_loader_s(self) -> None:
        assert etl.FILE_NAMES == {"overall": "bridgebench_overall.json", "security": "bridgebench_security.json", "reasoning": "bridgebench_reasoning.json"}
        for category, name in etl.FILE_NAMES.items():
            assert name == f"bridgebench_{category}.json", "the tab builds the path from the category"
            assert Path(BENCHMARKS_SOURCES_CONFIG[category]["path"]).name == name

    def test_the_overall_columns_the_tab_shows_are_numbers(self) -> None:
        config = tab.BENCHMARK_CATEGORIES["overall"]
        for model in _build()["overall"]["models"]:
            present = set(config["columns"]) & set(model)
            assert {"rank", "security", "reasoning", "speed"} <= present, (model["model"], present)
            assert {"overall", "frontend", "backend", "one_shot", "trustworthiness", "efficiency", "cost"} <= set(model), "the nine ratings and the overall, for the tab's next columns"
            assert all(isinstance(model[column], int) for column in config["numeric_cols"] & present), "the tab prints a value as it is: None would show as text"

    def test_the_category_files_carry_exactly_the_tab_s_columns(self) -> None:
        for category in ("security", "reasoning"):
            columns = tab.BENCHMARK_CATEGORIES[category]["columns"]
            assert columns == ["rank", "model", "score"]
            for model in _build()[category]["models"]:
                assert set(model) == set(columns)

    def test_the_tab_renders_the_written_files(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        etl.write_files(_build(), root / "data" / "benchmarks")
        monkeypatch.setattr(tab, "get_data_path", lambda *parts: str(root.joinpath("data", *parts)))
        for category in ("overall", "security", "reasoning"):
            shown = " ".join(_texts(tab._build_category_tab(category)))
            assert "Claude Opus 5.5" in shown and "Actualizado: 2026-12-01 12:00" in shown and "Modelos: 5" in shown, category
            assert "None" not in shown and "Sin datos" not in shown, category


class TestRun:
    """``run()``: one plain GET, one render only when needed, and every end without models: exit 1, last good files kept."""

    def test_the_plain_answer_writes_the_three_files(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """With the endpoint set and rows in the markup, no browser is started (the autouse fixture refuses any)."""
        caplog.set_level(logging.INFO, logger=etl.logger.name)
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        calls = _serve(monkeypatch, _FakeResponse(_page()))

        assert etl.run([]) == 0

        assert [call["url"] for call in calls] == [etl.LEADERBOARD_URL], "one GET per cycle"
        assert calls[0]["headers"]["User-Agent"] == SCRAPER_BRANDED_USER_AGENT
        assert calls[0]["timeout"] == etl.REQUEST_TIMEOUT
        overall = _written(root, "bridgebench_overall.json")
        assert overall["count"] == 5 and overall["read_via"] == "http" and overall["prices_checked"] == "Oct 14, 2026"
        assert datetime.fromisoformat(overall["generated_at"]).utcoffset() == timedelta(0), "a UTC instant"
        assert _written(root, "bridgebench_security.json")["count"] == 5 and _written(root, "bridgebench_reasoning.json")["count"] == 5
        assert "wrote 5 models" in caplog.text and "http" in caplog.text

    def test_without_the_endpoint_a_plain_answer_without_rows_fails(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        caplog.set_level(logging.WARNING, logger=etl.logger.name)  # the loud levels only: an address at INFO stays

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert "BROWSERLESS_ENDPOINT" in caplog.text and "kept" in caplog.text
        assert [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING] == [f"The plain answer of {etl.SOURCE} holds no leaderboard row"]  # the source by name, not by address
        assert etl.LEADERBOARD_URL not in caplog.text

    @pytest.mark.parametrize("status", [403, 404, 429])
    def test_a_refusal_is_not_answered_with_a_render(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int) -> None:
        """A 4xx is a refusal: no render, whatever the endpoint says (the autouse fixture refuses any browser)."""
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse("Forbidden", status=status), _FakeResponse(_page()))

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert str(status) in caplog.text and "not retried" in caplog.text and "kept" in caplog.text

    @pytest.mark.parametrize(
        "answer", [requests.ConnectionError("name or service not known"), requests.Timeout("read timed out"), _FakeResponse("Bad gateway", status=502), _FakeResponse("Service Unavailable", status=503)]
    )
    def test_a_site_that_cannot_be_reached_is_not_answered_with_a_render_either(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answer: Any) -> None:
        """A browser would not help: the site is down, or not answering. The render is for a page that needs one."""
        monkeypatch.setenv("BROWSERLESS_ENDPOINT", ENDPOINT)
        kept = _previous(root)
        _serve(monkeypatch, answer)

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert "could not be read" in caplog.text and "kept" in caplog.text

    def test_a_failed_get_is_logged_by_its_type_never_by_its_message(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The message of the request repeats the address of the page: the line keeps the type of the error, and the HTTP status when the
        page answered."""
        kept = _previous(root)
        caplog.set_level(logging.WARNING, logger=etl.logger.name)
        _serve(monkeypatch, requests.ConnectionError(f"Name or service not known for url: {etl.LEADERBOARD_URL}"))

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert [record.getMessage() for record in caplog.records] == ["BridgeBench page could not be read (ConnectionError); the last good files are kept"]

    def test_a_render_that_times_out_is_logged_by_its_type_never_by_its_message(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The message of a Playwright timeout quotes the address of the remote browser."""
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        _render(monkeypatch, _FakePage(_page(), error=PlaywrightTimeoutError(f"Timeout {etl.REQUEST_TIMEOUT * 1000}ms exceeded. navigating to {etl.LEADERBOARD_URL}, waiting until domcontentloaded")))
        caplog.set_level(logging.WARNING, logger=etl.logger.name)

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR] == [
            f"The BridgeBench render timed out after {etl.REQUEST_TIMEOUT} s (TimeoutError); the last good files are kept"
        ]
        assert etl.LEADERBOARD_URL not in caplog.text

    def test_the_render_is_used_only_when_the_plain_answer_has_no_row(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        browser = _render(monkeypatch, _FakePage(_page()))

        assert etl.run([]) == 0

        assert len(calls) == 1, "the plain GET comes first; the render is the exception"
        assert _written(root, "bridgebench_overall.json")["read_via"] == "browserless"
        assert browser.endpoints == [ENDPOINT]
        assert browser.context is not None and browser.context.page.visited == [{"url": etl.LEADERBOARD_URL, "wait_until": "domcontentloaded", "timeout": etl.REQUEST_TIMEOUT * 1000}]
        assert browser.context.options["user_agent"] == SCRAPER_BRANDED_USER_AGENT and browser.context.options["viewport"] == {"width": 1920, "height": 1080}
        assert browser.context.closed and browser.closed, "the page is released after the one navigation"

    def test_render_only_skips_the_plain_get(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        _render(monkeypatch, _FakePage(_page()))

        assert etl.run(["--render-only"]) == 0

        assert calls == [] and _written(root, "bridgebench_overall.json")["read_via"] == "browserless"

    def test_render_only_without_the_endpoint_fails(self, root: Path, caplog: pytest.LogCaptureFixture) -> None:
        kept = _previous(root)

        assert etl.run(["--render-only"]) == 1

        _assert_kept(root, kept)
        assert "BROWSERLESS_ENDPOINT" in caplog.text and "kept" in caplog.text

    def test_a_render_that_cannot_connect_keeps_the_files(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The remote browser cannot be reached: the run fails, and the message of Playwright, which quotes its address, stays out of the log (T-363)."""
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        _render(monkeypatch, _FakePage(_page()), error=PlaywrightError(f"connect_over_cdp: {ENDPOINT} refused"))

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert "could not start or navigate (Error)" in caplog.text and "kept" in caplog.text  # the type of the error is logged
        assert ENDPOINT not in caplog.text and "browserless.test" not in caplog.text

    def test_a_render_that_times_out_keeps_the_files(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        browser = _render(monkeypatch, _FakePage(_page(), error=PlaywrightTimeoutError("Timeout 90000ms exceeded.")))

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert "timed out" in caplog.text and "kept" in caplog.text
        assert browser.context is not None and browser.context.closed and browser.closed

    def test_a_render_of_an_empty_list_keeps_the_files(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """The page renders, but its list has no row: the poll gives up and the run fails."""
        kept = _previous(root)
        monkeypatch.setattr(etl, "ROWS_TIMEOUT_SECONDS", 0)
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        browser = _render(monkeypatch, _FakePage(EMPTY_LIST_PAGE))

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert browser.context is not None and browser.context.page.scripts, "the DOM was asked for its rows"
        assert "no leaderboard row" in caplog.text and "kept" in caplog.text
        assert browser.context.closed and browser.closed

    def test_the_render_polls_until_the_rows_are_there(self, root: Path, monkeypatch: pytest.MonkeyPatch, _no_wait: list[float]) -> None:
        """Rows that arrive late are waited for: the DOM answers 0 rows twice, then has them."""
        page = _FakePage(_page())
        answers = iter([0, 0])
        polls: list[str] = []
        monkeypatch.setattr(page, "evaluate", lambda script: (polls.append(script), next(answers, 5))[1])
        _serve(monkeypatch, _FakeResponse(CHALLENGE_PAGE))
        _render(monkeypatch, page)

        assert etl.run([]) == 0

        assert _written(root, "bridgebench_overall.json")["count"] == 5
        assert len(polls) == 3 and _no_wait == [1, 1], "one pause of a second between two polls"

    def test_a_row_count_that_differs_from_the_page_s_own_is_logged_not_fatal(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        html = _page().replace("5 models shown", "30 models shown")
        _serve(monkeypatch, _FakeResponse(html))

        assert etl.run([]) == 0

        assert "30" in caplog.text and "5" in caplog.text and _written(root, "bridgebench_overall.json")["count"] == 5

    def test_nothing_is_replaced_when_a_file_cannot_be_written(self, root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        """Every file is written to a temporary name first: a failure there leaves the last good set whole."""
        kept = _previous(root)
        _serve(monkeypatch, _FakeResponse(_page()))
        real_write = etl._write_json
        written: list[Path] = []

        def failing_second_write(path: Path, payload: dict[str, Any]) -> None:
            written.append(path)
            if len(written) == 2:
                raise OSError("No space left on device")
            real_write(path, payload)

        monkeypatch.setattr(etl, "_write_json", failing_second_write)

        assert etl.run([]) == 1

        _assert_kept(root, kept)
        assert "kept" in caplog.text

    def test_main_returns_the_exit_code(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(etl, "run", lambda argv=None: 1)

        assert etl.main() == 1
