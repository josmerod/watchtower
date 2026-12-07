"""What the auto-set of ``TimestampedModel`` does, as the docstring of its validator states it.

``set_updated_at`` fills ``updated_at`` with the clock when the build hands it an empty value. A validator runs on a value that is handed
over, not on a default: a record built without ``updated_at`` keeps ``None``; one built with ``updated_at=None``, ``""`` or ``0`` gets the
clock of the models; and so does a later assignment of ``None``, the model validating on assignment.

A sibling of ``test_stamp_fields.py``, which walks the stamps of ours in every model: here it is one validator of the base, on a plain
subclass of it. The clock is set where ``utc_now`` reads it, in ``src/utils/datetime_utils.py``, under the zone of Madrid and under UTC:
the auto-set has to write the wall clock of UTC whatever the zone of the process.
"""

import json
from datetime import UTC, datetime

import pytest

import src.utils.datetime_utils as the_clocks
from src.models.base import TimestampedModel
from Tests.etl.clocks import madrid_clock, utc_clock

MOMENT = datetime(2026, 12, 6, 12, 0, 0)  # the clock of the models, and what it is written as
ZONED = "2026-12-06T12:00:00+00:00"
BORN = datetime(2024, 5, 1, 10, 0)  # a date a record is built with (made up)
BORN_WRITTEN = "2024-05-01T10:00:00+00:00"
CLOCKS = [("madrid", madrid_clock), ("utc", utc_clock)]


class Plain(TimestampedModel):
    """The base alone: no field of its own, no validator of its own."""


@pytest.fixture(params=[zone for zone, _ in CLOCKS], ids=[f"under the clock of {zone}" for zone, _ in CLOCKS])
def the_clock(request, monkeypatch: pytest.MonkeyPatch) -> str:
    """Set the clock where ``utc_now`` reads it: the validator of the base calls that function, and the function reads ``datetime`` where it is defined."""
    monkeypatch.setattr(the_clocks, "datetime", dict(CLOCKS)[request.param](MOMENT.replace(tzinfo=UTC)))
    return request.param


def written(record: Plain, name: str) -> object:
    """What a dump writes under ``name``, as the ETLs write one: ``model_dump`` through ``json.dump(default=str)``."""
    return json.loads(json.dumps(record.model_dump(), default=str))[name]


def test_a_record_built_without_updated_at_keeps_none(the_clock: str) -> None:
    """No value is handed over for ``updated_at``, so the validator does not run. The clock is not kept out of the record: ``created_at`` takes it by its default factory."""
    record = Plain()

    assert record.updated_at is None
    assert record.model_dump(mode="json")["updated_at"] is None
    assert written(record, "updated_at") is None
    assert record.created_at == MOMENT  # the clock of the pin reached the record: the None above is the validator's doing, not a pin that missed


@pytest.mark.parametrize("empty", [None, "", 0], ids=["None", "an empty text", "zero"])
def test_a_record_built_with_an_empty_updated_at_gets_the_clock(the_clock: str, empty: object) -> None:
    """An empty value is handed over and the validator gives the clock instead: in memory the wall clock of UTC, and its zone in every dump."""
    record = Plain(updated_at=empty)

    assert record.updated_at == MOMENT
    assert record.model_dump(mode="json")["updated_at"] == ZONED
    assert written(record, "updated_at") == ZONED


def test_a_later_assignment_of_none_gets_the_clock(the_clock: str) -> None:
    """The model validates on assignment: the same ``None`` that leaves the field empty when the record is built without it fills it with the clock once it is assigned."""
    record = Plain()
    assert record.updated_at is None

    record.updated_at = None

    assert record.updated_at == MOMENT
    assert record.model_dump(mode="json")["updated_at"] == ZONED
    assert written(record, "updated_at") == ZONED


def test_a_date_that_is_not_empty_stays_as_it_came(the_clock: str) -> None:
    """The other half of the validator: a value that is not empty is returned as it is, and the clock is not written over it."""
    record = Plain(updated_at=BORN)

    assert record.updated_at == BORN
    assert record.model_dump(mode="json")["updated_at"] == BORN_WRITTEN
    assert written(record, "updated_at") == BORN_WRITTEN
