"""What the deduplicator says of an error (T-479): what ``error_text`` keeps in the handler that builds a group of duplicates.

``DeduplicationEngine.find_duplicates`` builds a ``DuplicateGroup`` out of every group of duplicates and marks its items,
inside a handler that wrote the error as it was. No request is made there, but errors of the ``try`` carry an address in
their message: the building of the group and the marking of the items are validations of the model library, whose message
names its documentation address, and a validator of a model may say an address of its own. The line says ``error_text`` now.
The level, the logger and the words stay, and so does what the handler does next: the group is left out and the search
goes on.

The address and the key below are made up.
"""

from __future__ import annotations

import logging

import pytest
from pydantic import field_validator

from src.data_quality.deduplication import DeduplicationEngine
from src.models.base import TimestampedModel

LOGGER = "src.data_quality.deduplication"
HOST = "example.invalid"  # made up
KEY = "NOT-A-REAL-KEY"  # made up
KEYED = f"https://{HOST}/registry/items?key={KEY}"  # made up: an address a validator of a model may name in its message
DOCS = "errors.pydantic.dev"  # the documentation address a validation error of the model library names


class Item(TimestampedModel):
    """An item of content."""

    title: str
    url: str = ""


class Refusing(Item):
    """An item whose model refuses to be marked as a duplicate, and says why with an address."""

    @field_validator("duplicate_group_id")
    @classmethod
    def _refuse_the_mark(cls, value: str | None) -> str | None:
        if value is not None:
            raise ValueError(f"the registry at {KEYED} refuses the item")
        return value


def twins(model: type[Item], title: str = "Made up, twice") -> list[Item]:
    """Two items that are duplicates: same title, same address."""
    return [model(title=title, url="https://example.invalid/made-up"), model(title=title, url="https://example.invalid/made-up")]  # made up


def errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What the logger of the module said at ERROR."""
    return [record for record in caplog.records if record.name == LOGGER and record.levelno == logging.ERROR]


def test_a_model_that_refuses_its_mark_with_an_address_is_said_by_its_class(caplog: pytest.LogCaptureFixture) -> None:
    """The items are duplicates, and their model refuses the mark with a message that quotes an address and its key: the
    validation of the assignment repeats it. The line says the class alone; the group is left out and both items stay, as
    unique ones, as before."""
    items = twins(Refusing)

    result = DeduplicationEngine().find_duplicates(items)

    (record,) = errors(caplog)
    assert record.getMessage() == "Error creating duplicate group duplicate_group_0: ValidationError"
    assert result.duplicate_groups == [] and result.duplicates_removed == 0
    assert len(result.unique_items) == 2


def test_a_local_error_keeps_its_message(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """The building of the group fails locally: the line keeps its message, with its class; the group is left out and the
    search goes on, as before."""
    engine = DeduplicationEngine()

    def fails(group_id: str, group: list[TimestampedModel], detection_method: str) -> None:
        raise ValueError("a local failure, made up")

    monkeypatch.setattr(engine, "_create_duplicate_group", fails)

    result = engine.find_duplicates(twins(Item))

    (record,) = errors(caplog)
    assert record.getMessage() == "Error creating duplicate group duplicate_group_0: ValueError: a local failure, made up"
    assert result.duplicate_groups == [] and len(result.unique_items) == 2


def test_a_group_that_is_built_says_nothing(caplog: pytest.LogCaptureFixture) -> None:
    """Two duplicates that are marked as they should: one group is built, one item stays, and nothing is logged at ERROR."""
    result = DeduplicationEngine().find_duplicates(twins(Item))

    assert errors(caplog) == []
    assert len(result.duplicate_groups) == 1 and len(result.unique_items) == 1 and result.duplicates_removed == 1


def test_the_two_addresses_are_named_nowhere(caplog: pytest.LogCaptureFixture) -> None:
    """Whatever the module logs of a refused marking names neither the address of the registry nor that of the
    documentation."""
    DeduplicationEngine().find_duplicates(twins(Refusing))

    said = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert said and all(HOST not in text and KEY not in text and DOCS not in text for text in said), said
