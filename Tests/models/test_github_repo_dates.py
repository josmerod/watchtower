"""``GithubRepoModel``: ``created_at`` and ``updated_at`` are the dates of GitHub, or nothing; the clock is in ``scraped_at``.

The same defect as in ``PackageModel`` (``Tests/models/test_package_model_dates.py``): the model re-types the two fields
of ``TimestampedModel`` from ``Stamp`` to a plain ``datetime``, and a validator is bound by the NAME of its function, so it
inherited ``set_updated_at`` from the base. The documentation of the search of GitHub lists ``created_at`` and ``updated_at``
as required in every item of an answer (REST API, `GET /search/repositories`), and the ETL copies them as they come, so
the defect stayed latent on the search: a repository built with ``updated_at=None``, as the ETL builds one whose item
carries none, took the clock of the run in the field, and a dump wrote it without its zone. That a record keeps ``None``
in a date its item does not bring is the matter of ``Tests/etl/test_github_analytics_stamps.py``.

The model declares a validator of the same name, which takes the base's place. The clock is pinned here where the
inherited validator reads it, in ``src.models.base``: were it to land in a date of the source, it would be ``NOW``.
"""

import json
from datetime import datetime, timedelta

import pytest

import src.models.base as the_base
from src.models.github_analytics import GithubRepoModel
from src.utils.datetime_utils import read_stamp, utc_now, utc_stamp

NOW = datetime(2026, 12, 6, 22, 43, 51)  # the clock of the models, pinned
BORN = "2024-05-01T10:00:00Z"  # a creation date as GitHub writes it (made up)


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The inherited validator reads ``utc_now`` in the module of the base: it is the only place our clock can enter a date of the source."""
    monkeypatch.setattr(the_base, "utc_now", lambda: NOW)


def _repo(**dates: object) -> GithubRepoModel:
    """A repository with the least the model asks for, and the dates given."""
    return GithubRepoModel(
        repo_id="1",
        name="made-up",
        full_name="someone/made-up",
        url="https://example.invalid/someone/made-up",  # made up: no such host
        owner_id="2",
        owner_name="someone",
        owner_type="user",
        data_source="github_search",
        original_id="someone/made-up",
        **dates,
    )


@pytest.mark.parametrize("given", [{}, {"created_at": None, "updated_at": None}], ids=["built without the two keys", "built with the two keys at None, as the ETL builds it"])
def test_a_repository_whose_source_gives_no_dates_keeps_none(given: dict[str, object]) -> None:
    """Neither date takes the clock: in memory, in the dump of the JSON mode, and in the dump the run summaries go through."""
    repo = _repo(**given)

    assert (repo.created_at, repo.updated_at) == (None, None)
    dumped = repo.model_dump(mode="json")
    assert (dumped["created_at"], dumped["updated_at"]) == (None, None)
    written = json.dumps(repo.model_dump(), default=str)
    assert (json.loads(written)["created_at"], json.loads(written)["updated_at"]) == (None, None)
    for form in (NOW.isoformat(), str(NOW), utc_stamp(NOW)):  # the clock as a dump could write it: with a T, with a space, with its zone
        assert form not in written, form


@pytest.mark.parametrize(("given", "kept"), [("2026-12-01T08:30:00Z", "2026-12-01T08:30:00Z"), ("2026-12-01T10:30:00+02:00", "2026-12-01T10:30:00+02:00"), ("2026-12-01T08:30:00", "2026-12-01T08:30:00")], ids=["with a Z", "with its offset", "without its zone"])
def test_a_repository_keeps_the_dates_of_the_source_as_they_came(given: str, kept: str) -> None:
    """The date of the source is not rewritten (T-409): the same instant in memory, aware or naive as GitHub wrote it, and the same text in the file."""
    repo = _repo(created_at=BORN, updated_at=given)

    assert repo.updated_at == datetime.fromisoformat(given.replace("Z", "+00:00"))  # read as the ETL reads it
    assert repo.model_dump(mode="json")["updated_at"] == kept
    assert repo.model_dump(mode="json")["created_at"] == BORN


def test_the_clock_of_the_run_is_in_scraped_at_and_names_its_zone() -> None:
    """``scraped_at`` is the stamp of ours, and a dump names its zone in the JSON mode and through ``default=str`` alike."""
    repo = _repo(updated_at=None)

    in_json = repo.model_dump(mode="json")["scraped_at"]
    by_str = json.loads(json.dumps(repo.model_dump(), default=str))["scraped_at"]

    for stamp in (in_json, by_str):
        assert stamp.endswith("+00:00"), stamp
        assert abs(read_stamp(stamp) - utc_now()) < timedelta(seconds=5), stamp  # the real clock: its factory was bound at the class, so the pin above does not reach it
    assert in_json == by_str
