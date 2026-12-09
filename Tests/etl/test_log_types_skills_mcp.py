"""What the modules of ``src/etl/skills_mcp`` say of a failed request (T-410): the type of the error, never its message nor an address.

The message of a failed request repeats the whole address that was asked for, with its query string, and an address can
carry a credential. A line that quoted the exception printed all of it, and a traceback printed it again. Here the request is
doubled: ``requests.get`` raises an error whose message holds a made-up address with a made-up key, or answers it. The log
is read then: no line at WARNING or above, nor anything captured, holds the address or the key; each line names the class of
the error; and the run ends as it ended before (the same exception, the same exit code, the same file left in place).

Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``). No request leaves this file,
and every file a module writes goes to tmp_path, never data/.
"""

import json
import logging
from pathlib import Path
from typing import Callable, TypeVar
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import requests

from Tests.etl import etl_log_types_support as s
from Tests.etl.skills_mcp_support import SNAPSHOT
from Tests.etl.skills_mcp_support import isolated_project_root as _isolated_project_root
from Tests.etl.skills_mcp_support import no_network as _no_network
from Tests.etl.skills_mcp_support import no_polite_wait as _no_polite_wait
from Tests.etl.skills_mcp_support import response as _response
from Tests.etl.skills_mcp_support import retry_without_waiting as _retry_without_waiting
from Tests.etl.skills_mcp_support import serve as _serve
from src.etl.skills_mcp import common
from src.models.skills_mcp import RankedItemModel
from src.utils.logging import StructuredFormatter

HOST = "example.invalid"
KEY = "NOT-A-REAL-KEY"  # made up, as the address is
ADDRESS = f"https://{HOST}/list?key={KEY}"  # an address that carries the key in its query string

_Mistake = TypeVar("_Mistake", bound=BaseException)


def raised(error: _Mistake) -> _Mistake:
    """``error``, raised here and caught at once: it carries a frame, as the error of a request does when it reaches a handler."""
    with pytest.raises(type(error)) as caught:
        raise error
    return caught.value


def no_answer() -> requests.exceptions.ConnectionError:
    """The error of a request nobody answered, as ``requests`` writes it: its message names the path that was asked for, the key included."""
    text = f"HTTPSConnectionPool(host='{HOST}', port=443): Max retries exceeded with url: {urlsplit(ADDRESS).path}?key={KEY} (Caused by NameResolutionError('<urllib3.connection.HTTPSConnection object>: Failed to resolve '{HOST}' ([Errno 11001] getaddrinfo failed)'))"
    return raised(requests.exceptions.ConnectionError(text))


def says_nothing_of_it(*texts: str) -> None:
    """``texts`` hold neither the address, nor its host, nor the key."""
    for text in texts:
        assert HOST not in text and KEY not in text and "example" not in text, text


def functions_in(frames: str) -> list[str]:
    """The function of each frame of ``frames``, the outermost call first and the most recent call last, as a traceback prints them."""
    return [line.rstrip().rsplit(" ", 1)[-1] for line in frames.splitlines() if line.startswith('  File "')]


def as_logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Every record captured, as the rotating file of the project writes it."""
    return [StructuredFormatter().format(record) for record in caplog.records]


# --- The shared pieces: one request, the run loop ---#

COMMON = common.logger.name


def _ranking() -> common.Ranking:
    """One ranking read at the made-up address, answered by a JSON list; nothing of it is ever built here: no answer is usable."""
    return common.Ranking(stem="toy", label="toy", url=ADDRESS, parse=json.loads, build=lambda entries, snapshot_at, first_seen: [], model=RankedItemModel)


OLD_FILE = '[{"title": "the old file"}]'  # a file of a former run holds records, as the loop writes them


def _previous_file(tmp_path: Path) -> Path:
    """The file of a former run, which a failed run must leave as it is."""
    previous = tmp_path / "toy_latest.json"
    previous.write_text(OLD_FILE, encoding="utf-8")
    return previous


@pytest.mark.parametrize(("failing", "said"), [(no_answer, "ConnectionError"), (lambda: _response("", 503), "HTTPError 503")], ids=["no-answer", "server-error"])
def test_a_ranking_that_cannot_be_fetched_is_logged_by_its_source_and_the_type_of_the_error(monkeypatch: pytest.MonkeyPatch, failing: Callable[[], Mock | requests.exceptions.RequestException], said: str, caplog: pytest.LogCaptureFixture) -> None:
    """The line of ``fetch`` named the address that was asked for, the key included, and quoted the error of the request. It answers ``None``, as before."""
    calls = _serve(monkeypatch, failing())

    with caplog.at_level(logging.WARNING, logger=COMMON):
        assert common.fetch(ADDRESS, source="Toy") is None

    assert len(calls) == 4  # the shared retry policy asks again, then gives up: as before
    assert [line.message for line in s.loud(caplog, COMMON)] == [f"Could not fetch the Toy ranking: {said}"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_run_whose_ranking_cannot_be_fetched_writes_nothing_and_fails_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Through the loop the six ETLs use: the previous file stays, the ranking counts as not read, and a run that read nothing fails, as before."""
    previous = _previous_file(tmp_path)
    _serve(monkeypatch, no_answer())

    with caplog.at_level(logging.WARNING, logger=COMMON):
        written = common.run_rankings((_ranking(),), source="Toy", now=SNAPSHOT, output_dir=tmp_path)

    assert written == {"toy": 0}
    assert previous.read_text(encoding="utf-8") == OLD_FILE
    assert [path.name for path in tmp_path.iterdir()] == ["toy_latest.json"]  # no snapshot of nothing
    assert [line.message for line in s.loud(caplog, COMMON)] == ["Could not fetch the Toy ranking: ConnectionError", "No answer from Toy for the toy ranking: toy_latest.json is left as it was"]
    with pytest.raises(RuntimeError, match="Toy ETL read nothing"):
        common.fail_if_nothing_read("Toy", written)
    says_nothing_of_it(caplog.text, *as_logged(caplog))


def test_a_ranking_whose_answer_carries_no_list_is_logged_without_its_address(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The line of an answer that carries no usable list named the address of the ranking. The previous file stays, as before."""
    previous = _previous_file(tmp_path)
    _serve(monkeypatch, _response("<html><h1>Moved</h1></html>"))

    with caplog.at_level(logging.WARNING, logger=COMMON):
        written = common.run_rankings((_ranking(),), source="Toy", now=SNAPSHOT, output_dir=tmp_path)

    assert written == {"toy": 0}
    assert previous.read_text(encoding="utf-8") == OLD_FILE
    assert [line.message for line in s.loud(caplog, COMMON)] == ["The toy ranking of Toy carries no usable list: the page changed or is blocked; toy_latest.json is left as it was"]
    says_nothing_of_it(caplog.text, *as_logged(caplog))
