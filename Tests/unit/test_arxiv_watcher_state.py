"""The arXiv watcher keeps its state when it could not read the source (T-335).

On 2026-12-02 the API answered 403 for hours. The watcher read each failed request as "no
papers": the first failure emptied its state silently, the next ones recorded a change with
nothing in it, and ``latest_papers.json`` ended with 0 papers while the ETL went on reading it.
Every file here lives under ``tmp_path`` and the session is a stub: nothing touches the network
or the checkout's ``data/``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from requests import HTTPError

from src.etl.arxiv.arxiv_etl import ArxivETL
from src.utils.logging import get_logger
from src.watchers import arxiv_watcher, base_watcher
from src.watchers.arxiv_watcher import ArxivWatcher

FORBIDDEN = HTTPError("403 Client Error: Forbidden for url: https://export.arxiv.org/api/query")


def _paper(number: int) -> dict[str, Any]:
    """A paper as the watcher stores it, built from its arXiv number."""
    return {
        "id": f"2401.{number:05d}v1",
        "title": f"Paper {number}",
        "authors": ["An Author"],
        "categories": ["cs.AI"],
        "summary": "Its abstract.",
        "published": "2024-01-01T00:00:00Z",
        "updated": "2024-01-01T00:00:00Z",
        "link": f"http://arxiv.org/abs/2401.{number:05d}v1",
        "pdf_url": None,
    }


def _feed(*numbers: int) -> str:
    """An Atom feed with one entry per arXiv number; none gives an empty feed."""
    entries = "".join(
        f"""
  <entry>
    <id>http://arxiv.org/abs/2401.{number:05d}v1</id>
    <title>Paper {number}</title>
    <summary>Its abstract.</summary>
    <author><name>An Author</name></author>
    <link rel="alternate" type="text/html" href="http://arxiv.org/abs/2401.{number:05d}v1"/>
    <category term="cs.AI"/>
    <published>2024-01-01T00:00:00Z</published>
    <updated>2024-01-01T00:00:00Z</updated>
  </entry>"""
        for number in numbers
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">{entries}\n</feed>\n'


class _Response:
    """What the session answers: a status and a body."""

    def __init__(self, text: str, status: int = 200) -> None:
        self.text = text
        self.status = status
        self.status_code = status  # what the watcher reads (T-336)
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise HTTPError(f"{self.status} Client Error for url: https://export.arxiv.org/api/query")


class _Session:
    """Answers each request with the next item of ``answers`` (an exception is raised, not returned)."""

    def __init__(self, *answers: Any) -> None:
        self.answers: list[Any] = list(answers)
        self.requests = 0
        self.headers: dict[str, str] = {}  # what the watcher sets on the session it is handed (T-336)

    def mount(self, prefix: str, adapter: Any) -> None:
        """The watcher replaces the retrying adapter of the shared session."""

    def get(self, url: str, timeout: int | None = None) -> _Response:
        self.requests += 1
        answer = self.answers.pop(0) if self.answers else _Response(_feed())
        if isinstance(answer, Exception):
            raise answer
        return answer


class _ProxyManager:
    """Hands out the stub session."""

    def __init__(self, session: _Session) -> None:
        self.session = session

    def get_session(self) -> _Session:
        return self.session


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The watcher's folder under a project root that is the temporary directory."""
    folder = tmp_path / "data" / "watchers" / "arxiv_test"
    folder.mkdir(parents=True)
    (folder / "events").mkdir()
    return folder


def _seed(folder: Path, papers: list[dict[str, Any]]) -> None:
    """A watcher that has already seen these papers."""
    state = {"last_check": "2026-12-01T16:34:29", "last_value": papers, "first_seen": "2025-05-08T04:46:48"}
    (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (folder / "latest_papers.json").write_text(json.dumps(papers), encoding="utf-8")


def _build(folder: Path, monkeypatch: pytest.MonkeyPatch, *answers: Any) -> tuple[ArxivWatcher, _Session]:
    """An ArxivWatcher rooted at the temporary directory, with the stub session and no waiting."""
    session = _Session(*answers)
    monkeypatch.setattr(arxiv_watcher, "time", SimpleNamespace(sleep=lambda seconds: None, monotonic=time.monotonic))
    with (
        patch.object(base_watcher, "get_project_root", return_value=folder.parents[2]),
        patch.object(base_watcher, "ensure_directories"),
    ):
        watcher = ArxivWatcher(name="arxiv_test", max_results=100)
    watcher.proxy_manager = _ProxyManager(session)
    return watcher, session


def _snapshot(folder: Path) -> dict[str, str]:
    """The two files a check may rewrite, as text."""
    return {name: (folder / name).read_text(encoding="utf-8") for name in ("state.json", "latest_papers.json")}


TWO_PAPERS = [_paper(1), _paper(2)]


class TestAFailedFetch:
    """The API refuses the request."""

    def test_the_request_raises_instead_of_returning_nothing(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``_fetch_query`` used to log the error and return the papers it had, here none."""
        watcher, session = _build(data_dir, monkeypatch, FORBIDDEN)
        with pytest.raises(HTTPError):
            watcher._fetch_query(watcher.AI_ML_CATEGORIES, 100)
        assert session.requests == 1

    def test_the_state_stays_and_nothing_is_recorded(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The state and the papers file are not rewritten, no event is written, and the run stops asking."""
        _seed(data_dir, TWO_PAPERS)
        watcher, session = _build(data_dir, monkeypatch, FORBIDDEN)
        before = _snapshot(data_dir)

        watcher.check()

        assert _snapshot(data_dir) == before
        assert list((data_dir / "events").iterdir()) == []
        assert watcher.previous_state["last_value"] == TWO_PAPERS
        assert watcher.last_check_skipped == "the fetch failed: 403 Client Error: Forbidden for url: https://export.arxiv.org/api/query"
        assert session.requests == 1

    def test_a_failed_group_counts_too(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The main query answered; a group that fails keeps the state all the same."""
        _seed(data_dir, TWO_PAPERS)
        watcher, session = _build(data_dir, monkeypatch, _Response(_feed(1, 2)), FORBIDDEN)
        before = _snapshot(data_dir)

        watcher.check()

        assert _snapshot(data_dir) == before
        assert list((data_dir / "events").iterdir()) == []
        assert watcher.last_check_skipped is not None and watcher.last_check_skipped.startswith("the fetch failed:")
        assert session.requests == 2

    def test_the_next_good_fetch_runs_the_check_again(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A skip is not a latch: the state moves with the next fetch that works."""
        _seed(data_dir, TWO_PAPERS)
        watcher, _ = _build(data_dir, monkeypatch, FORBIDDEN, _Response(_feed(1)))

        watcher.check()
        watcher.check()

        assert watcher.last_check_skipped is None
        assert watcher.previous_state["last_value"] == [_paper(1)]


class TestAnEmptyFetch:
    """The API answers 200 with no entry at all."""

    def test_the_state_stays_while_it_holds_papers(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """An empty answer cannot tell "no papers" from "the source gave nothing": it is not a change."""
        _seed(data_dir, TWO_PAPERS)
        watcher, _ = _build(data_dir, monkeypatch)
        before = _snapshot(data_dir)

        watcher.check()

        assert _snapshot(data_dir) == before
        assert list((data_dir / "events").iterdir()) == []
        assert watcher.last_check_skipped == "the fetch returned no papers while the state holds 2"

    def test_a_first_check_may_save_an_empty_state(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """With nothing to protect, the first check saves what it saw, as before."""
        watcher, _ = _build(data_dir, monkeypatch)

        watcher.check()

        assert watcher.last_check_skipped is None
        assert watcher.previous_state["last_value"] == []
        assert json.loads((data_dir / "latest_papers.json").read_text(encoding="utf-8")) == []


class TestAGoodFetch:
    """The check that runs as before: a new paper is recorded."""

    def test_a_new_paper_is_recorded_and_saved(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _seed(data_dir, [_paper(1)])
        watcher, _ = _build(data_dir, monkeypatch, _Response(_feed(1, 3)))

        watcher.check()

        assert watcher.last_check_skipped is None
        events = list((data_dir / "events").iterdir())
        assert [event.name[14:] for event in events] == ["_papers_changed.json"]
        recorded = json.loads(events[0].read_text(encoding="utf-8"))
        assert recorded["details"] == {"new_papers": ["2401.00003v1"], "updated_papers": [], "total_papers": 2}
        assert watcher.previous_state["last_value"] == [_paper(1), _paper(3)]
        assert json.loads((data_dir / "latest_papers.json").read_text(encoding="utf-8")) == [_paper(1), _paper(3)]
        assert json.loads((data_dir / "new_papers.json").read_text(encoding="utf-8")) == [_paper(3)]

    def test_a_state_that_holds_nothing_is_filled_without_an_event(self, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """The state the outage left behind: the first good fetch fills it and no paper is "new"."""
        _seed(data_dir, [])
        watcher, _ = _build(data_dir, monkeypatch, _Response(_feed(1, 2)))

        watcher.check()

        assert watcher.last_check_skipped is None
        assert list((data_dir / "events").iterdir()) == []
        assert not (data_dir / "new_papers.json").exists()
        assert watcher.previous_state["last_value"] == TWO_PAPERS
        assert json.loads((data_dir / "latest_papers.json").read_text(encoding="utf-8")) == TWO_PAPERS


class _WatcherStub:
    """What the ETL sees of a watcher whose check was skipped or ran."""

    def __init__(self, folder: Path, skipped: str | None) -> None:
        self.data_dir = folder
        self.last_check_skipped = skipped
        self.runs = 0

    def run(self, continuous: bool = True, max_runs: int | None = None) -> None:
        self.runs += 1


class TestTheETL:
    """``ArxivETL.extract`` reads the papers file only after a check that ran."""

    @pytest.mark.parametrize("skipped", [None, "the fetch failed: 403 Client Error"])
    def test_the_papers_file_is_read_only_after_a_check_that_ran(self, data_dir: Path, skipped: str | None) -> None:
        """After a skip the file still holds the previous papers: they are not this run's fetch."""
        etl = ArxivETL.__new__(ArxivETL)
        etl.logger = get_logger(__name__)
        watcher = _WatcherStub(data_dir, skipped)
        etl.watcher = watcher  # type: ignore[assignment]
        papers = [_paper(1), _paper(2)]
        (data_dir / "latest_papers.json").write_text(json.dumps(papers), encoding="utf-8")

        assert etl.extract() == (papers if skipped is None else [])
        assert watcher.runs == 1
