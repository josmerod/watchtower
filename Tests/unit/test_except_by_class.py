"""``except`` that caught nothing by class (T-495).

Until 2026-12-08 ``MockLLMClient.extract_structured_data()`` caught ``except:`` alone, which takes an interrupt or a task cancelled
like any error of a connection, and Ruff said nothing of it: ``E722`` was ignored since the first lint configuration. The client
catches now what its call can raise and lets the rest out, and Ruff names any bare ``except`` that comes back. The other ``except``
of that day, the closing of the HTTP session of the Microsoft skills watcher, went with the watcher the user retired (T-373).
"""

import tomllib
from pathlib import Path

import pytest
from pydantic import BaseModel

from src.intelligence.llm_client import MockLLMClient

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"  # the file of the repository, as Tests/unit/test_warning_filters.py reads it
TEXT = "A text nothing is done with: the mock client asks no model."
PROMPT = "A prompt nothing is done with."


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


def test_ruff_names_a_bare_except_again() -> None:
    """``E722`` was ignored from the first lint configuration. It is not any more, so Ruff, on every commit, names any bare ``except`` that comes back."""
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))

    assert "E722" not in config["tool"]["ruff"]["lint"]["ignore"]
