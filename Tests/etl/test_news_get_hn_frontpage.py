"""Hacker News front-page ETL: a run that reads nothing fails instead of ending with exit code 0.

A request that failed was logged and replaced by an empty list, and an answer without hits ended the run with exit code 0, so the cycle said ``SUCCESS`` while the previous file grew old. Both end the run with an error now, and the previous file is kept.

The page is one request, and no story of its answer is dropped (T-381): a hit the module cannot read fails the run, and each hit it reads is saved.

No test touches the network: ``requests.get`` is faked. None reads or writes the real ``data/``: the project root is a ``tmp_path``.
"""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import requests
import tenacity

from src.etl.news import news_get_hn_frontpage as etl

FOLDER = Path("data") / "news"
LATEST = "hn_frontpage_latest.json"
PREVIOUS = b'[{"title": "the story of yesterday"}]\r\n'
HIT = {"objectID": "42900001", "title": "One story", "url": "https://example.com/one", "points": 12, "num_comments": 3, "author": "ada", "created_at": "2026-12-05T10:00:00Z"}


class _Response:
    """The parts of a ``requests`` response the ETL reads."""

    def __init__(self, hits: list[dict[str, Any]]) -> None:
        self.hits = hits

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, list[dict[str, Any]]]:
        return {"hits": self.hits}


def _serve(monkeypatch: pytest.MonkeyPatch, answer: list[dict[str, Any]] | Exception) -> list[str]:
    """Make ``requests.get`` answer with ``answer``; returns the addresses asked."""
    calls: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> _Response:
        calls.append(url)
        if isinstance(answer, Exception):
            raise answer
        return _Response(answer)

    monkeypatch.setattr(etl.requests, "get", fake_get)
    return calls


@pytest.fixture(autouse=True)
def isolated_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every path the script resolves lands under tmp_path, so nothing is read or written under the checkout."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    return tmp_path


def _previous(root: Path) -> Path:
    """The file of the last run that read something."""
    path = root / FOLDER / LATEST
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, requests.ConnectionError("Name or service not known"))
    monkeypatch.setattr(etl.fetch_hn_frontpage.retry, "wait", tenacity.wait_none())  # the shared policy waits between attempts; not here

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(requests.ConnectionError):
        etl.main()

    assert len(calls) == 4  # 1 request + 3 retries, from src/utils/retry.py
    assert "Could not fetch HN front page: Name or service not known" in caplog.text  # the cause stays in the log
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]  # no dated copy of a failure


def test_an_answer_without_hits_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, [])

    with pytest.raises(RuntimeError, match="HN front page ETL read nothing"):
        etl.main()

    assert len(calls) == 1  # the API answered: nothing to retry
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]


def test_an_answer_with_one_hit_is_saved_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    calls = _serve(monkeypatch, [HIT])

    etl.main()

    assert calls == [etl.HN_ALGOLIA_URL]
    folder = tmp_path / FOLDER
    (entry,) = json.loads((folder / LATEST).read_text(encoding="utf-8"))
    assert {key: value for key, value in entry.items() if key != "fetched_at"} == {
        "source": "hn_frontpage",
        "source_category": "tech_discussion",
        "title": "One story",
        "link": "https://example.com/one",
        "hn_link": "https://news.ycombinator.com/item?id=42900001",
        "published": "2026-12-05T10:00:00Z",
        "summary": "\u2b06 12 points \u00b7 \U0001f4ac 3 comments \u00b7 by ada",
        "author": "ada",
        "points": 12,
        "num_comments": 3,
        "platform": "hackernews",
        "content_type": "discussion_thread",
        "language": "en",
        "region": "global",
    }
    dated = [path for path in folder.iterdir() if path.name != LATEST]
    assert len(dated) == 1 and dated[0].name.startswith("hn_frontpage_2") and json.loads(dated[0].read_text(encoding="utf-8")) == [entry]  # the dated copy of the run


def test_a_hit_that_cannot_be_read_fails_the_run_and_keeps_the_previous_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """The page is one request and the module has no handler around a hit: a hit of an unexpected shape is not dropped in silence, the run fails on it and the previous file stays.

    The guard for the claim that this module swallows the failure of each story as its sibling does (T-381): there is nothing to swallow here.
    """
    previous = _previous(tmp_path)
    calls = _serve(monkeypatch, [HIT, "not a hit"])

    with pytest.raises(AttributeError):
        etl.main()

    assert calls == [etl.HN_ALGOLIA_URL]  # the error is not one the shared policy retries
    assert previous.read_bytes() == PREVIOUS
    assert [path.name for path in previous.parent.iterdir()] == [LATEST]  # no dated copy of a failure


def test_every_hit_of_the_listing_is_saved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """No story of the answer is left out: each hit is one entry of the file, in the order of the answer."""
    second = {**HIT, "objectID": "42900002", "title": "Another story"}
    third = {**HIT, "objectID": "42900003", "title": "A third"}
    calls = _serve(monkeypatch, [HIT, second, third])

    etl.main()

    assert calls == [etl.HN_ALGOLIA_URL]
    saved = json.loads((tmp_path / FOLDER / LATEST).read_text(encoding="utf-8"))
    assert [entry["title"] for entry in saved] == ["One story", "Another story", "A third"]
