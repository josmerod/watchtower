"""What the enrichment says of an error (T-479): what ``error_text`` keeps in the one handler of the module.

``ContentEnricher.enrich_batch`` asks an LLM client for each item, inside a handler that wrote the error as it was. The two
clients the module ships swallow the errors of their requests, so today none reaches the handler; a client that lets them out
hands it a request error. And the fields the handler fills are validated on assignment: the error of that validation names an
address (the documentation of the model library). The line says ``error_text`` now. The level, the logger and the words stay,
and so does what the handler does next: the batch goes on, and the item is left as it was.

The client is a double: no request is made. The address and the key below are made up.
"""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
import requests
from pydantic import Field

from src.intelligence import enrichment
from src.intelligence.enrichment import ContentEnricher, EnrichmentResult
from src.models.base import AIEnhancedModel, TimestampedModel

LOGGER = "src.intelligence.enrichment"
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/v1/chat/completions?key={KEY}"  # made up: the address of a completion, as the error of a failed request repeats it
DOCS = "errors.pydantic.dev"  # the documentation address a validation error of the model library names


class Item(TimestampedModel, AIEnhancedModel):
    """An item the enrichment may fill."""

    id: str
    title: str
    content: str


class Narrow(Item):
    """An item whose summary may hold three characters: the enrichment cannot write its own into it."""

    ai_summary: str | None = Field(default=None, max_length=3)


def refused() -> requests.HTTPError:
    """The error ``requests`` raises for a refusal: its message repeats the address that was asked for, key included."""
    response = requests.Response()
    response.status_code = 403
    response.reason = "Forbidden"
    response.url = KEYED
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        return error
    raise AssertionError("raise_for_status raised nothing")


@pytest.fixture()
def enricher(monkeypatch: pytest.MonkeyPatch) -> tuple[ContentEnricher, MagicMock]:
    """An enricher on a double of the LLM client."""
    client = MagicMock()
    monkeypatch.setattr(enrichment, "get_llm_client", lambda: client)
    return ContentEnricher(), client


def errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What the logger of the module said at ERROR."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]


def test_a_client_that_lets_its_request_error_out_is_said_by_its_class(enricher: tuple[ContentEnricher, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """The client raises the error of its request: the line says the class, with the status; the batch goes on and the item
    is left as it was, as before."""
    batch, client = enricher
    item = Item(id="made-up-1", title="Made up", content="A content, made up.")
    client.extract_structured_data.side_effect = refused()

    assert batch.enrich_batch([item]) == [item]

    (record,) = errors(caplog)
    assert record.getMessage() == "Failed to enrich item made-up-1: HTTPError 403"
    assert item.ai_summary is None


def test_a_local_error_keeps_its_message(enricher: tuple[ContentEnricher, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """The client fails locally: the line keeps its message, with its class; the batch goes on."""
    batch, client = enricher
    item = Item(id="made-up-1", title="Made up", content="A content, made up.")
    client.extract_structured_data.side_effect = KeyError("choices")

    assert batch.enrich_batch([item]) == [item]

    (record,) = errors(caplog)
    assert record.getMessage() == "Failed to enrich item made-up-1: KeyError: 'choices'"
    assert item.ai_summary is None


def test_a_summary_the_item_cannot_hold_is_said_by_the_class(enricher: tuple[ContentEnricher, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """The client answers, and the item cannot hold the summary: the validation of the assignment names an address of its
    own. The line says the class alone; the batch goes on and the item is left as it was."""
    batch, client = enricher
    item = Narrow(id="made-up-1", title="Made up", content="A content, made up.")
    client.extract_structured_data.return_value = EnrichmentResult(summary="A summary longer than three characters.", tags=["made-up"], insight=None)

    assert batch.enrich_batch([item]) == [item]

    (record,) = errors(caplog)
    assert record.getMessage() == "Failed to enrich item made-up-1: ValidationError"
    assert DOCS not in record.getMessage()
    assert item.ai_summary is None


def test_a_client_that_answers_nothing_says_nothing(enricher: tuple[ContentEnricher, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """No answer is no error: nothing is logged and the item is left as it was, as before."""
    batch, client = enricher
    item = Item(id="made-up-1", title="Made up", content="A content, made up.")
    client.extract_structured_data.return_value = None

    assert batch.enrich_batch([item]) == [item]

    assert errors(caplog) == []
    assert item.ai_summary is None


def test_an_item_is_enriched_as_it_was(enricher: tuple[ContentEnricher, MagicMock], caplog: pytest.LogCaptureFixture) -> None:
    """The client answers and the item can hold it: the item is enriched, and nothing is logged at ERROR."""
    batch, client = enricher
    item = Item(id="made-up-1", title="Made up", content="A content, made up.")
    client.extract_structured_data.return_value = EnrichmentResult(summary="Made up.", tags=["made-up"], insight="Why it matters.")

    assert batch.enrich_batch([item]) == [item]

    assert errors(caplog) == []
    assert (item.ai_summary, item.ai_tags, item.ai_insight) == ("Made up.", ["made-up"], "Why it matters.")
