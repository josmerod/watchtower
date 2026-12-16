"""The Replicate trending ETL: a refusal fails the run instead of looking empty.

Until 2026-12-06 a status other than 200, a request that got no answer and an answer that is not JSON each logged one
line and returned an empty list, and ``main()`` ended with the exit code 0 and nothing saved: the cycle printed
SUCCESS over a run that read nothing. The ETL is keyed (``REPLICATE_API_TOKEN``): without the key it keeps its one
quiet line and the exit code 0, because a user who has not opted in owes the source nothing. An empty collection is
the only empty answer.

Nothing here reaches the network: ``requests.get`` is replaced by a function that answers from a constant. Every
file goes to tmp_path, never data/.
"""

import json
import logging
import re
from pathlib import Path

import pytest
import requests

from src.constants.etl import WATCHTOWER_USER_AGENT
from src.etl.ai_platforms import replicate_models_etl as replicate

OUTPUT = Path("data") / "ai_platforms"
KEY = "a-key-written-for-this-test-only"  # never a real one; the tests check it stays out of every file and log
COLLECTION = json.dumps({"results": [{"model": {"name": "sdxl", "owner": "stability-ai", "url": "https://replicate.com/stability-ai/sdxl"}, "tags": ["image"]}]})
SDXL = ("sdxl", "stability-ai", "https://replicate.com/stability-ai/sdxl", "replicate")


class Answer:
    """What requests.get returns, reduced to what the ETL reads."""

    def __init__(self, status: int, body: str) -> None:
        self.status_code = status
        self._body = body

    def json(self):
        return json.loads(self._body)


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A temp project root without the key: every file goes under it, and no test inherits one."""
    monkeypatch.setattr(replicate, "get_project_root", lambda: str(tmp_path))
    monkeypatch.setattr(replicate, "ensure_directories", lambda dirs: None)
    monkeypatch.delenv(replicate.ENV_KEY, raising=False)
    (tmp_path / OUTPUT).mkdir(parents=True)
    return tmp_path


def answer(monkeypatch: pytest.MonkeyPatch, status: int, body: str) -> list[tuple[str, dict]]:
    """Replace requests.get: every call is answered with the status and the body, and its address and headers recorded."""
    calls: list[tuple[str, dict]] = []

    def get(url, headers=None, timeout=None) -> Answer:
        calls.append((url, headers))
        return Answer(status, body)

    monkeypatch.setattr(replicate.requests, "get", get)
    return calls


def lines(caplog: pytest.LogCaptureFixture) -> str:
    return "\n".join(record.getMessage() for record in caplog.records)


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


def written(root: Path) -> list[Path]:
    return sorted((root / OUTPUT).glob("*.json"))


def test_without_the_key_nothing_is_asked_and_nothing_is_written(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The user has not opted in: one quiet line, the exit code 0, no request and no file."""
    monkeypatch.setattr(replicate.requests, "get", lambda *args, **kwargs: pytest.fail("no key, no request"))
    with caplog.at_level(logging.INFO, logger=replicate.logger.name):
        replicate.main()

    assert written(root) == []
    assert "REPLICATE_API_TOKEN not set" in lines(caplog)
    assert warnings_of(caplog) == []


@pytest.mark.parametrize(
    ("status", "body"),
    [
        pytest.param(401, '{"detail": "nope"}', id="a refused key"),
        pytest.param(429, "", id="the quota"),
        pytest.param(500, "", id="the API own error"),
        pytest.param(200, "not json", id="not JSON"),
        pytest.param(200, "[]", id="a list where an object was expected"),
        pytest.param(200, '{"models": []}', id="another shape"),
        pytest.param(200, '{"results": [{"no": "model"}]}', id="results that name no model"),
    ],
)
def test_a_refusal_fails_the_run_instead_of_looking_empty(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, status: int, body: str) -> None:
    """What the API answered is said with the status alone, and the run ends non-zero with no file over the previous one."""
    monkeypatch.setenv(replicate.ENV_KEY, KEY)
    answer(monkeypatch, status, body)
    with caplog.at_level(logging.INFO, logger=replicate.logger.name), pytest.raises(SystemExit) as exited:
        replicate.main()

    assert exited.value.code == 1
    assert written(root) == []
    said = warnings_of(caplog)
    assert len(said) == 1
    assert said[0].startswith("Replicate models ETL failed: ")
    if status != 200:  # the status is said; never the body, which may quote the key it refused
        assert said[0].endswith(f"answered {status}")
    assert KEY not in lines(caplog)


def test_a_request_that_gets_no_answer_fails_the_run_and_keeps_the_key_out_of_the_log(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The exception of a failed request quotes the request, header included: the line says the type alone (T-397)."""
    monkeypatch.setenv(replicate.ENV_KEY, KEY)

    def get(url, headers=None, timeout=None):
        raise requests.exceptions.ConnectionError(f"no answer to {url} with {headers['Authorization']}")

    monkeypatch.setattr(replicate.requests, "get", get)
    with caplog.at_level(logging.INFO, logger=replicate.logger.name), pytest.raises(SystemExit) as exited:
        replicate.main()

    assert exited.value.code == 1
    assert warnings_of(caplog) == ["Replicate models ETL failed: no answer (ConnectionError)"]
    assert KEY not in lines(caplog)
    assert written(root) == []


def test_an_empty_collection_is_an_empty_answer_not_a_failure(root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv(replicate.ENV_KEY, KEY)
    answer(monkeypatch, 200, '{"results": []}')
    with caplog.at_level(logging.INFO, logger=replicate.logger.name):
        replicate.main()

    assert written(root) == []
    assert warnings_of(caplog) == []


def test_the_models_are_saved_dated_and_latest_never_with_the_key(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both files carry the same records, and each stamp says it is in UTC."""
    monkeypatch.setenv(replicate.ENV_KEY, KEY)
    calls = answer(monkeypatch, 200, COLLECTION)

    replicate.main()

    assert calls == [(replicate.BASE_URL, {"Authorization": f"Token {KEY}", "User-Agent": WATCHTOWER_USER_AGENT})]  # the agent of the project, as every reader
    files = written(root)
    assert len(files) == 2
    assert re.fullmatch(r"replicate_trending_\d{8}_\d{6}\.json", files[0].name)
    assert [path.name for path in files[1:]] == ["replicate_trending_latest.json"]
    for path in files:
        text = path.read_text(encoding="utf-8")
        saved = json.loads(text)
        assert [(item["name"], item["owner"], item["url"], item["platform"]) for item in saved] == [SDXL]
        # shaped for the column of the Tech Radar (T-407), as the records of Ollama are
        assert [(item["title"], item["link"], item["summary"]) for item in saved] == [("stability-ai/sdxl", SDXL[2], "image")]
        assert "source" not in saved[0]  # the column names its file: no key of a registry to name
        assert saved[0]["fetched_at"].endswith("+00:00")
        assert KEY not in text


def test_a_model_without_an_owner_is_titled_by_its_name_and_its_summary_keeps_the_words(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fields the Tech Radar reads (T-407): the title says owner and name, or the name alone; the summary joins the tags that are words."""
    monkeypatch.setenv(replicate.ENV_KEY, KEY)
    answer(monkeypatch, 200, json.dumps({"results": [{"model": {"name": "flux-dev", "url": "https://replicate.com/flux-dev"}, "tags": ["image", 7, None]}]}))

    [item] = replicate.fetch_replicate_trending()

    assert (item["title"], item["link"], item["summary"], item["tags"]) == ("flux-dev", "https://replicate.com/flux-dev", "image", ["image", 7, None])
