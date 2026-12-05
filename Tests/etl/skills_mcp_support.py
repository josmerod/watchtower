"""Shared fakes of the Skills & MCPs ETL tests (T-141): canned HTTP answers, a server that hands them out in order, and the three autouse fixtures every test file of the subpackage needs.

No test of these ETLs touches the network: the autouse ``no_network`` fixture makes a real ``requests.get`` fail the test, and each test serves the answers it wants with ``serve``.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from src.etl.skills_mcp import common

FIXTURES_DIR = Path(__file__).parent / "fixtures"
SNAPSHOT = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)
SNAPSHOT_TEXT = "2026-12-01T06:00:00Z"
SNAPSHOT_STAMP = "20261201_060000"


def fixture_text(name: str) -> str:
    """A captured answer under ``Tests/etl/fixtures/``, as text."""
    with open(FIXTURES_DIR / name, encoding="utf-8") as f:
        return f.read()


def response(body: str = "", status: int = 200, headers: dict[str, str] | None = None) -> Mock:
    """A fake ``requests.Response`` carrying a body."""
    result: Mock = Mock()
    result.status_code = status
    result.content = body.encode("utf-8")
    result.headers = headers or {}
    if status >= 500:
        result.raise_for_status.side_effect = requests.HTTPError(f"{status} Server Error")
    else:
        result.raise_for_status.return_value = None
    return result


def json_response(document: Any, status: int = 200) -> Mock:
    return response(json.dumps(document), status, {"content-type": "application/json"})


def serve(monkeypatch: pytest.MonkeyPatch, *answers: Mock | Exception) -> list[dict[str, Any]]:
    """Make ``requests.get`` answer with ``answers`` in order (the last one repeats); returns the calls."""
    calls: list[dict[str, Any]] = []

    def fake_get(url: str, **kwargs: Any) -> Mock:
        calls.append({"url": url, **kwargs})
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "get", fake_get)
    return calls


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The Skills & MCPs ETL tests never touch the network")

    monkeypatch.setattr(requests, "get", refused)


@pytest.fixture(autouse=True)
def retry_without_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common.http_get.retry, "sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def no_polite_wait(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the pauses between two requests instead of waiting them out."""
    sleeps: list[float] = []
    monkeypatch.setattr(common.time, "sleep", sleeps.append)
    return sleeps


@pytest.fixture(autouse=True)
def isolated_project_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Send the default output folder (``data/skills_mcp/`` of the project) to pytest's ``tmp_path``.

    These ETLs are plain modules: they resolve ``data/`` through ``get_project_root()``, which answers with the
    root of the global file-system manager. That manager is made once per process (T-323) with the root
    ``WATCHTOWER_PROJECT_ROOT`` names, or else the folder of the package's own tree, the checkout; in this process
    it may have been made before any test, so the variable alone redirects nothing here. Without this fixture a
    call without ``output_dir`` would write wherever that root points: into the checkout's ``data/`` when it is the
    checkout (T-218). The tests pass ``output_dir`` anyway; this is the belt to that brace.
    """
    monkeypatch.setattr(common, "get_project_root", lambda: str(tmp_path))
    return tmp_path
