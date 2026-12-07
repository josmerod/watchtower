"""``PackageModel``: ``created_at`` and ``updated_at`` are the dates of the registry, or nothing; the clock is in ``scraped_at``.

The model re-types the two fields of ``TimestampedModel`` from ``Stamp`` to a plain ``datetime``: they hold a date of
the source, written as it came (T-409). But a validator is bound by the NAME of its field, so the model also inherited
``set_updated_at`` from the base: built with ``updated_at=None``, as the ETL builds a package whose registry gives no
update date, the field took ``utc_now()`` and a dump wrote it without its zone. In production, on 2026-12-06, the 87
packages of the cycle came out with the moment of the run in ``updated_at``, and not a date of any package.

The model declares a validator of the same name, which takes the base's place. The clock is pinned here where the
inherited validator reads it, in ``src.models.base``: were it to land in a date of the source, it would be ``NOW``.
"""

import json
from datetime import datetime, timedelta

import pytest

import src.models.base as the_base
from src.models.package_registry import PackageModel
from src.utils.datetime_utils import read_stamp, utc_now, utc_stamp

NOW = datetime(2026, 12, 6, 22, 43, 51)  # the clock of the models, pinned: the hour of the cycle production ran
CREATED = "2016-10-09T07:26:19.280421Z"  # a creation date as crates.io writes it (made up)


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The inherited validator reads ``utc_now`` in the module of the base: it is the only place our clock can enter a date of the source."""
    monkeypatch.setattr(the_base, "utc_now", lambda: NOW)


def _package(**dates: object) -> PackageModel:
    """A package with the least the model asks for, and the dates given."""
    return PackageModel(package_id="npm_made-up", name="made-up", registry="npm", original_id="npm_made-up", **dates)


@pytest.mark.parametrize("given", [{}, {"created_at": None, "updated_at": None}], ids=["built without the two keys", "built with the two keys at None, as the ETL builds it"])
def test_a_package_whose_registry_gives_no_dates_keeps_none(given: dict[str, object]) -> None:
    """Neither date takes the clock: in memory, in the dump of the JSON mode, and in the dump the run summaries go through."""
    package = _package(**given)

    assert (package.created_at, package.updated_at) == (None, None)
    dumped = package.model_dump(mode="json")
    assert (dumped["created_at"], dumped["updated_at"]) == (None, None)
    written = json.dumps(package.model_dump(), default=str)
    assert (json.loads(written)["created_at"], json.loads(written)["updated_at"]) == (None, None)
    for form in (NOW.isoformat(), str(NOW), utc_stamp(NOW)):  # the clock as a dump could write it: with a T, with a space, with its zone
        assert form not in written, form


@pytest.mark.parametrize(("given", "kept"), [("2024-05-01T10:00:00Z", "2024-05-01T10:00:00Z"), ("2024-05-01T12:00:00+02:00", "2024-05-01T12:00:00+02:00"), ("2024-05-01T10:00:00", "2024-05-01T10:00:00")], ids=["with a Z", "with its offset", "without its zone"])
def test_a_package_keeps_the_dates_of_the_registry_as_they_came(given: str, kept: str) -> None:
    """The date of the source is not rewritten (T-409): the same instant in memory, aware or naive as the registry wrote it, and the same text in the file."""
    package = _package(created_at=CREATED, updated_at=given)

    assert package.updated_at == datetime.fromisoformat(given.replace("Z", "+00:00"))  # read as the ETL reads it
    assert package.model_dump(mode="json")["updated_at"] == kept
    assert package.model_dump(mode="json")["created_at"] == CREATED


def test_the_clock_of_the_run_is_in_scraped_at_and_names_its_zone() -> None:
    """``scraped_at`` is the stamp of ours, and a dump names its zone in the JSON mode and through ``default=str`` alike."""
    package = _package(updated_at=None)

    in_json = package.model_dump(mode="json")["scraped_at"]
    by_str = json.loads(json.dumps(package.model_dump(), default=str))["scraped_at"]

    for stamp in (in_json, by_str):
        assert stamp.endswith("+00:00"), stamp
        assert abs(read_stamp(stamp) - utc_now()) < timedelta(seconds=5), stamp  # the real clock: its factory was bound at the class, so the pin above does not reach it
    assert in_json == by_str
