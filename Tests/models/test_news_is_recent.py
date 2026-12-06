"""Whether an article is recent reads its publication date with or without its zone (T-409).

``published_at`` is the source's date: some sources give it aware (with ``Z`` or an offset) and others without.
``is_recent`` subtracted it from the naive clock of ``utc_now()`` and raised ``TypeError`` on an aware date; nothing calls it today.
"""

from datetime import datetime

import pytest

import src.models.news as the_module
from src.models.news import NewsArticleModel

NOW = datetime(2026, 12, 6, 12, 0)  # the clock of the models, pinned: the day of ``is_recent`` opens on the 5th at noon

# The same instant said the three ways a source says a date: without its zone (UTC), in UTC, in another zone. The recent one
# is 20 hours before NOW and the old one 25. In the other zone their wall clocks fall on the other side of the window, so a
# fix that dropped the zone instead of converting it would answer the opposite.
RECENT = ["2026-12-05T16:00:00", "2026-12-05T16:00:00Z", "2026-12-05T11:00:00-05:00"]
OLD = ["2026-12-05T11:00:00", "2026-12-05T11:00:00Z", "2026-12-05T13:00:00+02:00"]
WAYS = ["without a zone", "in UTC", "in another zone"]


def _article(published_at: str | None) -> NewsArticleModel:
    """An article with the least the model asks for, and the publication date given."""
    return NewsArticleModel(title="An article", url="https://example.invalid/article", source_name="A source", published_at=published_at)  # a test value: no such host


@pytest.mark.parametrize("published_at", RECENT, ids=WAYS)
def test_a_recent_article_is_recent_whichever_way_its_date_names_its_zone(monkeypatch: pytest.MonkeyPatch, published_at: str) -> None:
    """Aware or naive: the same instant is inside the window, and nothing raises."""
    monkeypatch.setattr(the_module, "utc_now", lambda: NOW)

    assert _article(published_at).is_recent() is True


@pytest.mark.parametrize("published_at", OLD, ids=WAYS)
def test_an_old_article_is_not_recent_whichever_way_its_date_names_its_zone(monkeypatch: pytest.MonkeyPatch, published_at: str) -> None:
    """Aware or naive: the same instant is outside the window."""
    monkeypatch.setattr(the_module, "utc_now", lambda: NOW)

    assert _article(published_at).is_recent() is False


def test_the_window_is_the_one_the_caller_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """An article of 20 hours ago is recent for a day, and not for 12 hours."""
    monkeypatch.setattr(the_module, "utc_now", lambda: NOW)
    article = _article("2026-12-05T16:00:00+00:00")

    assert article.is_recent() is True
    assert article.is_recent(hours=12) is False


def test_an_article_without_a_publication_date_is_not_recent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(the_module, "utc_now", lambda: NOW)

    assert _article(None).is_recent() is False
