"""Unit tests for the GitHub trending ETL (T-078): a run that reads nothing fails instead of exiting 0.

Until T-362 / T-363 a failed request was logged and answered with an empty list, so the ``@with_retry`` retries
never happened and the cycle printed ``SUCCESS`` while the source was dead. No test reaches GitHub:
``requests.get`` is faked and the project root is ``tmp_path``.
"""

import json
import logging

import pytest
import requests
import tenacity

from src.etl.github import github_trending_etl as etl
from Tests.etl import etl_log_types_support as s

PREVIOUS = b'[{"repo": "yesterday"}]\n'  # the file of the last good run, byte for byte


def _card(repo, description, language, stars_today, total_stars):
    """One trending ``article.Box-row`` mirroring live markup (T-078 probe)."""
    owner, name = repo.split("/", 1)
    return (
        '<article class="Box-row">\n'
        ' <h2 class="h3 lh-condensed">\n'
        f'  <a class="Link" href="/{repo}"><span class="text-normal">{owner} /</span> {name}</a>\n'
        " </h2>\n"
        f' <p class="col-9 color-fg-muted my-1">{description}</p>\n'
        ' <div class="f6 color-fg-muted mt-2">\n'
        f'  <span itemprop="programmingLanguage">{language}</span>\n'
        f'  <a class="Link Link--muted" href="/{repo}/stargazers">{total_stars}</a>\n'
        f'  <span class="d-inline-block float-sm-right">{stars_today}</span>\n'
        " </div>\n"
        "</article>\n"
    )


PAGE = "<html><body><main>" + _card("octo/widget", "Runs anywhere", "Python", "3,128 stars today", "12,404") + _card("octo/gadget", "Runs elsewhere", "", "", "") + "</main></body></html>"


class _Response:
    """A well-formed answer of the page: its HTML."""

    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        return None


def _no_wait(monkeypatch):
    """The shared retry policy waits between attempts; not in a test."""
    monkeypatch.setattr(etl.fetch_github_trending.retry, "wait", tenacity.wait_none())


def _answer(monkeypatch, handler):
    """Make ``requests.get`` call ``handler`` and return the list of the attempts."""
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        return handler(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", get)
    return attempts


def _with_previous_file(root):
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / "data" / "github" / "github_trending_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_a_failed_request_fails_the_run_keeps_the_previous_file_and_is_tried_four_times(monkeypatch, tmp_path):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)

    def refusing(url, **kwargs):
        raise etl.requests.ConnectionError("connection refused")

    attempts = _answer(monkeypatch, refusing)

    with pytest.raises(etl.requests.ConnectionError, match="connection refused"):
        etl.main()

    assert len(attempts) == 4  # 1 + the 3 retries of @with_retry: real now that the error propagates
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before  # no dated copy of a failure, no empty file


def test_a_failed_request_is_logged_by_its_type_and_its_status_never_by_its_address_and_the_run_raises_as_before(monkeypatch, tmp_path, caplog):
    """The line of the page that could not be read and the line of the wrapper say what ``error_text`` says: neither the address that was asked for, nor the key in it, nor the message that repeats both (T-410). The run raises the error and keeps the previous file, as before."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)
    monkeypatch.setattr(etl, "TRENDING_URL", "https://example.invalid/trending?key=NOT-A-REAL-KEY")  # made up, and so is its key

    def refusing(url, **kwargs):
        raise s.http_error(url, status=503)

    attempts = _answer(monkeypatch, refusing)

    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(requests.HTTPError):
        etl.main()

    said = [record.getMessage() for record in caplog.records if record.name == etl.logger.name]
    assert said == ["Could not fetch the GitHub trending page: HTTPError 503"] * 4 + ["GitHub trending ETL failed: HTTPError 503"]  # once per attempt, then the wrapper
    assert not any(record.exc_info for record in caplog.records)  # no traceback in the log: the raise brings it
    assert len(attempts) == 4 and previous.read_bytes() == PREVIOUS and _files(tmp_path) == before
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text and "Server Error" not in caplog.text


@pytest.mark.parametrize("page", ["<html><body><main></main></body></html>", "<html><body>Just a moment...</body></html>"], ids=["no row", "another page"])
def test_a_page_without_repositories_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, page):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)
    attempts = _answer(monkeypatch, lambda url, **kwargs: _Response(page))

    with pytest.raises(RuntimeError, match="GitHub trending ETL read nothing"):
        etl.main()

    assert len(attempts) == 1  # a well-formed answer is not retried: there is nothing to wait for
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before


def test_a_page_with_repositories_is_saved_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    _answer(monkeypatch, lambda url, **kwargs: _Response(PAGE))

    etl.main()

    latest = tmp_path / "data" / "github" / "github_trending_latest.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    assert [record["repo"] for record in saved] == ["octo/widget", "octo/gadget"]  # rank order kept
    first = saved[0]
    assert first["link"] == "https://github.com/octo/widget" and first["language"] == "Python" and first["description"] == "Runs anywhere"
    assert first["stars_today"] == 3128 and first["total_stars"] == 12404  # comma-grouped -> int
    (dated,) = [path for path in latest.parent.glob("github_trending_2*.json")]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the snapshot of the same run
