"""The age of a repository reads a creation date with or without its zone (T-409).

``created_at`` is the source's date: GitHub names its zone, and a file of before does not. ``age_days`` subtracted it from the
naive clock of the models and raised on an aware date; nothing calls it today.
"""

from datetime import datetime

import pytest

import src.models.github_analytics as the_module
from src.models.github_analytics import GithubRepoModel

NOW = datetime(2026, 12, 6, 12, 0)  # the clock of the models, pinned: 949 days after the creation date below


def _repo(created_at: str | None) -> GithubRepoModel:
    """A repository with the least the model asks for, and the creation date given."""
    return GithubRepoModel(
        repo_id="1",
        name="repo",
        full_name="owner/repo",
        url="https://example.invalid/owner/repo",  # a test value: no such host
        owner_id="2",
        owner_name="owner",
        owner_type="user",
        data_source="github_search",
        original_id="owner/repo",
        created_at=created_at,
    )


@pytest.mark.parametrize("created_at", ["2024-05-01T10:00:00", "2024-05-01T10:00:00Z", "2024-05-01T12:00:00+02:00"])
def test_the_age_is_the_same_whichever_way_the_date_names_its_zone(monkeypatch: pytest.MonkeyPatch, created_at: str) -> None:
    """Naive, UTC or another zone: the same instant gives the same age, in days."""
    monkeypatch.setattr(the_module, "utc_now", lambda: NOW)

    assert _repo(created_at).age_days == 949


def test_a_repository_without_a_creation_date_has_no_age() -> None:
    assert _repo(None).age_days is None
