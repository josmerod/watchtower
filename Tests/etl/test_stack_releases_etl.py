"""Tests of the end of a run of the mi-stack releases ETL (src/etl/github/stack_releases_etl.py).

No network: ``requests.get`` is replaced, per repository, and the files go to pytest's ``tmp_path``. The parsing
and the save function have their tests in ``Tests/unit/test_tech_radar_sources.py``; these pin what ``main()``
ends with:

- Not one repository gives a release (every feed refused, unreadable or empty): a ``RuntimeError``, and nothing
  is written, as the run already did. It used to exit 0, like a quiet day.
- Some do, fewer than half: a partial run, which ends as it always did (exit 0, the previous files stay).
- At least half do: the releases are saved.

A repository counts as read when its feed gives a release, not when it merely answers.
"""

import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from src.etl.github import stack_releases_etl as etl

REPOS = [f"{cfg['owner']}/{cfg['repo']}" for cfg in etl.STACK_REPOS]
READ_NOTHING = f"Mi-stack releases ETL read nothing: 0/{len(REPOS)} stack repos gave a release; nothing was saved and the previous file is kept"
LAST_GOOD = [{"repo": "n8n", "title": "LAST-GOOD"}]
Answer = Mock | Exception


def _response(body: bytes = b"", status: int = 200) -> Mock:
    """A fake ``requests.Response``: ``raise_for_status`` raises on an error status, as the real one does, carrying the response."""
    result: Mock = Mock()
    result.status_code = status
    result.content = body
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(f"{status} {'Server' if status >= 500 else 'Client'} Error", response=result)
    else:
        result.raise_for_status.return_value = None
    return result


def _feed(*tags: str) -> Mock:
    """A well-formed ``releases.atom`` with one entry per tag, newest first; an empty feed for no tag."""
    entries = "".join(
        f'<entry><id>tag:github.com,2008:Repository/{position}/some/tools/{tag}</id><updated>2026-11-{20 - position:02d}T10:00:00Z</updated>'
        f'<link rel="alternate" type="text/html" href="https://github.com/some/tools/releases/tag/{tag}"/>'
        f"<title>{tag}</title><content type='html'>&lt;p&gt;Release {tag}.&lt;/p&gt;</content></entry>"
        for position, tag in enumerate(tags, 1)
    )
    document = f'<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom"><title>Releases</title>{entries}</feed>'
    return _response(document.encode("utf-8"))


def _serve(monkeypatch: pytest.MonkeyPatch, feeds: dict[str, Answer], others: Answer) -> list[str]:
    """Make ``requests.get`` answer ``owner/repo`` from ``feeds`` and every other repository with ``others``; returns what was asked, in order."""
    asked: list[str] = []

    def fake_get(url: str, **kwargs: Any) -> Mock:
        asked.append(url.split("github.com/", 1)[1].removesuffix("/releases.atom"))
        answer = feeds.get(asked[-1], others)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return asked


def _tree(folder: Path) -> dict[str, bytes]:
    """Every file under ``folder``, by relative path and byte for byte."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


def _latest(tmp_path: Path) -> list[dict[str, Any]]:
    return json.loads((tmp_path / "data" / "github" / "stack_releases_latest.json").read_text(encoding="utf-8"))


@pytest.fixture
def last_good(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The files a previous run left under the tmp root. Returns the pauses between two repositories, recorded instead of waited."""
    folder = tmp_path / "data" / "github"
    folder.mkdir(parents=True)
    (folder / "stack_releases_20261101_060000.json").write_text(json.dumps(LAST_GOOD), encoding="utf-8")
    (folder / "stack_releases_latest.json").write_text(json.dumps(LAST_GOOD), encoding="utf-8")
    (folder / "run_summary_latest.json").write_text('{"etl_name": "stack_releases", "repos_ok": 6}', encoding="utf-8")
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl._fetch_feed.retry, "sleep", lambda seconds: None)  # the retry does not wait
    pauses: list[float] = []
    monkeypatch.setattr(etl.time, "sleep", pauses.append)
    return pauses


def test_every_feed_refused_fails_the_run_and_keeps_the_previous_files(tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    before = _tree(tmp_path)
    asked = _serve(monkeypatch, {}, _response(b"", 403))

    with caplog.at_level("ERROR", logger=etl.logger.name), pytest.raises(RuntimeError) as failed:
        etl.main()

    assert str(failed.value) == READ_NOTHING
    assert f"Mi-stack ETL failed: {READ_NOTHING}" in caplog.text
    assert list(dict.fromkeys(asked)) == REPOS  # every repository is asked, in order; how many times is the shared retry's policy, pinned in Tests/unit/test_retry.py
    assert last_good == [etl.FEED_DELAY_SECONDS] * (len(REPOS) - 1)  # the pause between two repositories stays
    assert _tree(tmp_path) == before  # nothing written, nothing stamped with this run


def test_a_network_error_on_every_feed_fails_the_run_without_writing(tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch):
    before = _tree(tmp_path)
    asked = _serve(monkeypatch, {}, requests.ConnectionError("name or service not known"))

    with pytest.raises(RuntimeError) as failed:
        etl.main()

    assert str(failed.value) == READ_NOTHING
    assert list(dict.fromkeys(asked)) == REPOS and _tree(tmp_path) == before  # every repository is asked; the attempts per feed are the retry's, not this module's


def test_a_feed_without_a_release_on_every_repository_fails_the_run(tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch):
    before = _tree(tmp_path)
    asked = _serve(monkeypatch, {}, _feed())  # every repository answers a well-formed feed that holds no entry

    with pytest.raises(RuntimeError) as failed:
        etl.main()

    assert str(failed.value) == READ_NOTHING
    assert asked == REPOS and _tree(tmp_path) == before  # a feed that answers is not asked again


def test_every_repository_giving_a_release_saves_the_run(tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch):
    asked = _serve(monkeypatch, {repo: _feed("v1.0.0", "v0.9.0") for repo in REPOS}, AssertionError("every repository has its feed"))

    etl.main()

    latest = _latest(tmp_path)
    assert len(latest) == 2 * len(REPOS) and latest[0]["tag"] == "v1.0.0"  # two releases each, newest first
    assert {release["repo"] for release in latest} == {repo.split("/")[1] for repo in REPOS}
    assert asked == REPOS and last_good == [etl.FEED_DELAY_SECONDS] * (len(REPOS) - 1)
    assert len(list((tmp_path / "data" / "github").glob("stack_releases_2*.json"))) == 2  # the previous run's snapshot and this run's
    summary = json.loads((tmp_path / "data" / "github" / "run_summary_latest.json").read_text(encoding="utf-8"))
    assert summary["repos_ok"] == len(REPOS) and summary["records_loaded"] == 2 * len(REPOS)


@pytest.mark.parametrize("others", [_response(b"", 403), _feed()], ids=["others-refused", "others-answer-nothing"])
@pytest.mark.parametrize("answering", [REPOS[:1], REPOS[:2]], ids=["one-of-six", "two-of-six"])
def test_fewer_than_half_the_repositories_giving_a_release_is_a_partial_run_that_keeps_the_previous_files(
    tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, answering: list[str], others: Answer
):
    before = _tree(tmp_path)
    asked = _serve(monkeypatch, {repo: _feed("v1.0.0", "v0.9.0") for repo in answering}, others)

    with caplog.at_level("WARNING", logger=etl.logger.name):
        etl.main()  # ends as it always did: exit 0, and a repository that answers without a release does not count as read

    assert f"Partial run ({len(answering)}/{len(REPOS)} repos)" in caplog.text
    assert "Mi-stack ETL produced no usable data; previous outputs kept." in caplog.text and "read nothing" not in caplog.text
    assert list(dict.fromkeys(asked)) == REPOS and _tree(tmp_path) == before  # every repository asked once at least, nothing written


def test_half_the_repositories_giving_a_release_save_the_run(tmp_path: Path, last_good: list[float], monkeypatch: pytest.MonkeyPatch):
    answering = REPOS[: len(REPOS) // 2]
    _serve(monkeypatch, {repo: _feed("v1.0.0") for repo in answering}, _response(b"", 403))

    etl.main()

    assert {release["repo"] for release in _latest(tmp_path)} == {repo.split("/")[1] for repo in answering}
