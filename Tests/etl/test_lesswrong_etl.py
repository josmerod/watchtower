"""Unit tests for the LessWrong GraphQL ETL: a run that reads nothing fails instead of exiting 0.

Until T-362 / T-363 a failed request, and even a GraphQL answer carrying ``errors``, was logged and answered with
an empty list, so the cycle printed ``SUCCESS`` while the source was dead. No test reaches LessWrong:
``requests.post`` is faked and the project root is ``tmp_path``.
"""

import json
import logging

import pytest

from src.etl.intelligence import lesswrong_etl as etl
from Tests.etl import etl_log_types_support as s

PREVIOUS = b'[{"guid": "yesterday"}]\n'  # the file of the last good run, byte for byte


def _post(post_id, title, published="2026-08-26T10:00:00.000Z"):
    """One post as the GraphQL API returns it."""
    return {
        "_id": post_id,
        "title": title,
        "pageUrl": f"/posts/{post_id}",
        "postedAt": published,
        "baseScore": 12,
        "commentCount": 3,
        "user": {"displayName": "Ana", "username": "ana"},
        "htmlBody": "<p>A <i>summary</i> &amp; more</p>",
        "tags": [{"name": "AI", "slug": "ai"}, {"slug": "nameless"}],
    }


def _answer(*posts):
    """A well-formed GraphQL answer: no ``errors``, and ``posts`` in ``data``."""
    return {"data": {"posts": {"results": list(posts)}}}


class _Response:
    """What ``requests.post`` answers: a status and a JSON payload."""

    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise etl.requests.HTTPError(f"{self.status_code} Server Error")

    def json(self):
        return self._payload


def _post_answering(monkeypatch, handler):
    """Make ``requests.post`` call ``handler`` and return the list of the attempts."""
    attempts = []

    def post(url, **kwargs):
        attempts.append(url)
        return handler(url, **kwargs)

    monkeypatch.setattr(etl.requests, "post", post)
    return attempts


def _with_previous_file(root):
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / "data" / "lesswrong" / "lesswrong_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _refusing(kind):
    def handler(url, **kwargs):
        if kind == "connection error":
            raise etl.requests.ConnectionError("connection refused")
        if kind == "HTTP error":
            return _Response({}, status_code=503)
        return _Response({"errors": [{"message": "slow down"}], "data": None})

    return handler


@pytest.mark.parametrize("kind", ["connection error", "HTTP error", "GraphQL errors"])
def test_a_failed_request_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, caplog, kind):
    """The request's own exception ends the run; a GraphQL answer with ``errors`` is a failed request too."""
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    caplog.set_level(logging.INFO, logger=etl.logger.name)
    attempts = _post_answering(monkeypatch, _refusing(kind))

    if kind == "GraphQL errors":
        with pytest.raises(RuntimeError, match="slow down") as caught:
            etl.main()
        assert "GraphQL Errors: [{'message': 'slow down'}]" in caplog.text  # today's line, with the errors' text
    else:
        error = etl.requests.ConnectionError if kind == "connection error" else etl.requests.HTTPError
        with pytest.raises(error):
            etl.main()

    assert len(attempts) == 1  # no retry policy on this fetch
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before  # no dated copy of a failure, no empty file


@pytest.mark.parametrize("payload", [_answer(), {}], ids=["no posts", "no data key"])
def test_an_answer_without_posts_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, payload):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    attempts = _post_answering(monkeypatch, lambda url, **kwargs: _Response(payload))

    with pytest.raises(RuntimeError, match="LessWrong ETL read nothing"):
        etl.main()

    assert len(attempts) == 1
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before


def test_a_source_with_posts_is_saved_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    _post_answering(monkeypatch, lambda url, **kwargs: _Response(_answer(_post("a", "A long read"), _post("b", "A short one"))))

    etl.main()

    folder = tmp_path / "data" / "lesswrong"
    saved = json.loads((folder / "lesswrong_latest.json").read_text(encoding="utf-8"))
    assert [(record["guid"], record["link"]) for record in saved] == [("a", "https://www.lesswrong.com/posts/a"), ("b", "https://www.lesswrong.com/posts/b")]
    (first, second) = saved
    assert first["source"] == "lesswrong" and first["title"] == "A long read" and first["summary"] == "A summary & more"  # plain text, not the markup
    assert first["author"] == "Ana" and first["tags"] == ["AI"] and first["score"] == 12 and first["published"] == "2026-08-26T10:00:00+00:00"
    assert first["fetched_at"] and second["fetched_at"]  # stamped per post, as the module always did
    (dated,) = [path for path in folder.glob("lesswrong_2*.json")]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the timestamped copy of the same run


# --- T-410 (points 3 and 5): what the line says of a request that failed ----------------------------------
# The message of a request error repeats the whole address that was asked for, and an address can carry a key in its
# query. The line says of the error what ``error_text`` says: its class and its status, never its message; a local
# error keeps its class and its message. The address here is made up (https://example.invalid/...) and so is its key.
KEYED = "https://example.invalid/graphql?key=NOT-A-REAL-KEY"

# How every request ends, and what the line says of the error it ends in.
_ENDS = {
    "a 503": (lambda: s.http_error(KEYED, status=503), "HTTPError 503"),
    "no answer": (lambda: s.http_error(KEYED, kind=etl.requests.ConnectionError), "ConnectionError"),
    "a page that cannot be read": (lambda: TypeError("changed input"), "TypeError: changed input"),
}


class _PageThatCannotBeRead:
    """What ``requests.post`` answers: a status, and a body that raises ``error`` when it is read."""

    status_code = 200

    def __init__(self, error):
        self._error = error

    def raise_for_status(self):
        return None

    def json(self):
        raise self._error


@pytest.mark.parametrize("kind", list(_ENDS))
def test_the_line_of_a_failed_request_names_the_class_of_the_error_and_its_status_never_its_address(monkeypatch, tmp_path, caplog, kind):
    """One line for the error of a request, as before; it names the class of the error, and neither the address nor its key."""
    make_error, said = _ENDS[kind]
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(etl, "GRAPHQL_URL", KEYED)
    caplog.set_level(logging.WARNING, logger=etl.logger.name)

    def post(url, **kwargs):
        error = make_error()
        if isinstance(error, etl.requests.RequestException):  # a request error is raised, as the library raises it
            raise error
        return _PageThatCannotBeRead(error)  # a local error is raised where the body is read

    attempts = _post_answering(monkeypatch, post)

    with pytest.raises(type(make_error())):
        etl.main()

    assert attempts == [KEYED]
    assert s.loud(caplog, etl.logger.name) == [s.Said("ERROR", f"Failed to fetch LessWrong GraphQL: {said}", False)]
    assert "example.invalid" not in caplog.text and "NOT-A-REAL-KEY" not in caplog.text
