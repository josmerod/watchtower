"""The two ``except`` that caught nothing by class (T-495).

Until 2026-12-08 ``MockLLMClient.extract_structured_data()`` and the closing of the HTTP session of the Microsoft skills watcher
caught ``except:`` alone, which takes an interrupt or a task cancelled like any error of a connection, and Ruff said nothing of it:
``E722`` was ignored since the first lint configuration. Each catches now what its call can raise and lets the rest out, and Ruff names
any bare ``except`` that comes back.

Nothing here asks anything of the network: the watcher reads its page through the HTTP client doubled in the support module.
"""

import logging
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from pydantic import BaseModel

from src.intelligence.llm_client import MockLLMClient
from src.watchers import ms_skills_watcher
from Tests.unit.ms_skills_watcher_support import KEYED_PAGE, client, every_line, holds_the_class_alone, page_refused, said, watcher

__all__ = ["every_line"]  # the autouse fixture of the support module reaches this module by its import

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"  # the file of the repository, as Tests/unit/test_warning_filters.py reads it
TEXT = "A text nothing is done with: the mock client asks no model."
PROMPT = "A prompt nothing is done with."
THE_PAGE = "<html><body>Applied Skills</body></html>"  # what the client answers: the watcher takes it for the browse page of the catalog


class WithADefault(BaseModel):
    summary: str = ""


class WithARequiredField(BaseModel):
    summary: str


def a_callable_that_takes_an_argument(value: object) -> None:
    """Not a schema: it takes no empty call."""
    return None


def test_the_mock_client_gives_an_empty_instance_when_the_schema_allows_one() -> None:
    assert MockLLMClient().extract_structured_data(TEXT, WithADefault, PROMPT) == WithADefault()


@pytest.mark.parametrize("schema", [WithARequiredField, a_callable_that_takes_an_argument], ids=["a-model-that-refuses-an-empty-instance", "a-callable-that-takes-an-argument"])
def test_the_mock_client_gives_none_when_the_schema_gives_no_empty_instance(schema) -> None:
    """A model that refuses an empty instance raises a ``ValueError``, and a callable that takes an argument a ``TypeError``: the real client answers None when it cannot read the text, and the mock answers the same."""
    assert MockLLMClient().extract_structured_data(TEXT, schema, PROMPT) is None


def test_an_error_of_another_class_out_of_the_schema_comes_out_of_the_mock_client() -> None:
    """A bare ``except`` answered None for anything, a broken schema included: the caller then went on with an answer that never was."""

    class Broken:
        def __init__(self) -> None:
            raise RuntimeError("the schema is broken")

    with pytest.raises(RuntimeError, match="the schema is broken"):
        MockLLMClient().extract_structured_data(TEXT, Broken, PROMPT)


def answering_the_page(client) -> None:
    """The client answers the page on its first attempt."""
    client.get = lambda url, **keywords: SimpleNamespace(status_code=200, text=THE_PAGE)


def refusing_to_close(client, error: BaseException) -> None:
    """The client raises ``error`` when its session is closed."""

    def close() -> None:
        raise error

    client.close = close


def test_a_session_that_cannot_be_closed_costs_the_reading_nothing(watcher, client, caplog: pytest.LogCaptureFixture) -> None:
    """The page was read and its session cannot be closed: the HTML comes out as it would, and one line at DEBUG says the class of the error."""
    answering_the_page(client)
    refusing_to_close(client, RuntimeError("the pool is already closed"))

    assert watcher._get_browse_page_html(KEYED_PAGE) == THE_PAGE

    (record,) = said(caplog, logging.DEBUG, "Could not close the session")
    assert record.getMessage() == "Could not close the session: RuntimeError: the pool is already closed"


def test_an_interrupt_that_comes_while_the_session_is_closed_is_not_hidden(watcher, client) -> None:
    """The bare ``except`` took it for an error of the connection, and the reading answered the page as if nothing had happened: an interrupt comes out now."""
    answering_the_page(client)
    refusing_to_close(client, KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        watcher._get_browse_page_html(KEYED_PAGE)


def test_nothing_is_closed_when_the_client_could_not_be_built(watcher, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The session is not built and the reading says so by the class of the error: the closing keeps quiet, since there is nothing to close."""
    failure = page_refused("Session")

    def no_client() -> None:
        raise failure

    monkeypatch.setattr(ms_skills_watcher, "requests", SimpleNamespace(Session=no_client, exceptions=requests.exceptions))

    assert watcher._get_browse_page_html(KEYED_PAGE) is None

    (record,) = said(caplog, logging.ERROR, "Critical error in _get_browse_page_html")
    assert holds_the_class_alone(record, failure)
    assert said(caplog, logging.DEBUG, "Could not close the session") == []


def test_ruff_names_a_bare_except_again() -> None:
    """``E722`` was ignored from the first lint configuration. It is not any more, so Ruff, on every commit, names any bare ``except`` that comes back."""
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))

    assert "E722" not in config["tool"]["ruff"]["lint"]["ignore"]
