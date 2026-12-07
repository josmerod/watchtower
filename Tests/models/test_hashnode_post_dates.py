"""``HashnodePostModel``: ``updated_at`` is the date of the post, or nothing; the clock is in ``scraped_at``.

The same defect as in ``PackageModel`` (``Tests/models/test_package_model_dates.py``) and ``GithubRepoModel``
(``Tests/models/test_github_repo_dates.py``): the model re-types ``updated_at`` of ``TimestampedModel`` from ``Stamp``
to a plain ``datetime``, and a validator is bound by the NAME of its function, so it inherited ``set_updated_at`` from the
base. The ETL hands the model ``None`` when its answer carries no ``updatedAt``, or one it cannot read, and the post then
took the clock of the run in the field: a dump wrote it without its zone. The ETL is out of the cycle and nothing reads its
file (``run_all_etl_orchestrator.py``), so no file of production met it: the same defect, all the same.

The model declares a validator of the same name, which takes the base's place. The clock is pinned here where the
inherited validator reads it, in ``src.models.base``: were it to land in a date of the source, it would be ``NOW``.
"""

import json
from datetime import datetime, timedelta

import pytest

import src.models.base as the_base
from src.models.hashnode import HashnodePostModel
from src.utils.datetime_utils import read_stamp, utc_now, utc_stamp

NOW = datetime(2026, 12, 6, 22, 43, 51)  # the clock of the models, pinned
PUBLISHED = "2026-11-20T09:30:00Z"  # a publication date as Hashnode writes it (made up)


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The inherited validator reads ``utc_now`` in the module of the base: it is the only place our clock can enter a date of the source."""
    monkeypatch.setattr(the_base, "utc_now", lambda: NOW)


def _post(**dates: object) -> HashnodePostModel:
    """A post with the least the model asks for, and the dates given."""
    return HashnodePostModel(
        post_id="made-up-1",
        title="Made up",
        slug="made-up",
        url="https://example.invalid/made-up",  # made up: no such host
        author_id="a1",
        author_name="someone",
        author_username="someone",
        original_id="made-up-1",
        **dates,
    )


@pytest.mark.parametrize("given", [{}, {"published_at": None, "updated_at": None}], ids=["built without the two keys", "built with the two keys at None, as the ETL builds it"])
def test_a_post_whose_source_dates_no_update_keeps_none(given: dict[str, object]) -> None:
    """Neither date of the source takes the clock: in memory, in the dump of the JSON mode, and in the dump the run summaries go through."""
    post = _post(**given)

    assert (post.published_at, post.updated_at) == (None, None)
    dumped = post.model_dump(mode="json")
    assert (dumped["published_at"], dumped["updated_at"]) == (None, None)
    written = json.dumps(post.model_dump(), default=str)
    assert (json.loads(written)["published_at"], json.loads(written)["updated_at"]) == (None, None)
    for form in (NOW.isoformat(), str(NOW), utc_stamp(NOW)):  # the clock as a dump could write it: with a T, with a space, with its zone
        assert form not in written, form


@pytest.mark.parametrize(("given", "kept"), [("2026-12-01T18:45:10Z", "2026-12-01T18:45:10Z"), ("2026-12-01T20:45:10+02:00", "2026-12-01T20:45:10+02:00"), ("2026-12-01T18:45:10", "2026-12-01T18:45:10")], ids=["with a Z", "with its offset", "without its zone"])
def test_a_post_keeps_the_dates_of_the_source_as_they_came(given: str, kept: str) -> None:
    """The date of the source is not rewritten (T-409): the same instant in memory, aware or naive as the source wrote it, and the same text in the file."""
    post = _post(published_at=PUBLISHED, updated_at=given)

    assert post.updated_at == datetime.fromisoformat(given.replace("Z", "+00:00"))  # read as the ETL reads it
    assert post.model_dump(mode="json")["updated_at"] == kept
    assert post.model_dump(mode="json")["published_at"] == PUBLISHED


def test_the_clock_of_the_run_is_in_scraped_at_and_names_its_zone() -> None:
    """``scraped_at`` is the stamp of ours, and a dump names its zone in the JSON mode and through ``default=str`` alike."""
    post = _post(updated_at=None)

    in_json = post.model_dump(mode="json")["scraped_at"]
    by_str = json.loads(json.dumps(post.model_dump(), default=str))["scraped_at"]

    for stamp in (in_json, by_str):
        assert stamp.endswith("+00:00"), stamp
        assert abs(read_stamp(stamp) - utc_now()) < timedelta(seconds=5), stamp  # the real clock: its factory was bound at the class, so the pin above does not reach it
    assert in_json == by_str
