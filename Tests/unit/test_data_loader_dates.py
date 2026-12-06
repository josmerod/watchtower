"""T-307: the date a record is shown by when the source's own name for it is none of the usual ones.

``get_sortable_date`` tries a fixed list of fields in order; a source names the one that dates its records
through ``date_field`` in its registry. Pure helpers only: no files, no network.
"""

from datetime import UTC, datetime

from src.api import routers
from src.services.data_loader import EXPANDED_SOURCES_CONFIG, SORTABLE_DATE_FIELDS, format_article_date, get_sortable_date

NO_DATE = datetime.min.replace(tzinfo=UTC)


def test_the_usual_order_is_untouched():
    """A Stack Exchange question and a trending repository are not articles: the common list does not know their dates."""
    question = {"last_activity_at": "2026-12-02T13:46:58+00:00", "title": "q"}
    repo = {"created_at": "2015-03-04T00:00:00Z", "pushed_at": "2026-12-01T10:00:00Z", "title": "r"}
    assert get_sortable_date(question) == NO_DATE
    assert get_sortable_date(repo) == datetime(2015, 3, 4, tzinfo=UTC)
    assert "last_activity_at" not in SORTABLE_DATE_FIELDS and "pushed_at" not in SORTABLE_DATE_FIELDS


def test_the_source_names_the_field_that_dates_its_records():
    question = {"last_activity_at": "2026-12-02T13:46:58+00:00", "title": "q"}
    repo = {"created_at": "2015-03-04T00:00:00Z", "pushed_at": "2026-12-01T10:00:00Z", "title": "r"}

    assert get_sortable_date(question, "last_activity_at") == datetime(2026, 12, 2, 13, 46, 58, tzinfo=UTC)
    assert get_sortable_date(repo, "pushed_at") == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert format_article_date(repo, "pushed_at") == "2026-12-01 10:00 UTC"


def test_an_empty_named_field_falls_back_to_the_usual_ones():
    """A repository that was never pushed, or a source whose records only sometimes carry the field."""
    repo = {"created_at": "2015-03-04T00:00:00Z", "pushed_at": None, "title": "r"}

    assert get_sortable_date(repo, "pushed_at") == datetime(2015, 3, 4, tzinfo=UTC)
    assert get_sortable_date({"title": "x"}, "pushed_at") == NO_DATE
    assert format_article_date({"title": "x"}, "pushed_at") == "Sin fecha"


def test_the_two_registries_name_their_field():
    assert EXPANDED_SOURCES_CONFIG["github_analytics"]["date_field"] == "pushed_at"
    assert EXPANDED_SOURCES_CONFIG["stackexchange"]["date_field"] == "last_activity_at"
    assert EXPANDED_SOURCES_CONFIG["kaggle"]["date_field"] == "last_updated"
    assert all("date_field" not in config for key, config in EXPANDED_SOURCES_CONFIG.items() if key not in ("github_analytics", "stackexchange", "kaggle"))


def test_the_unified_item_says_the_last_push_of_a_repository(monkeypatch):
    sources = {"github_analytics": {"path": "repos.json", "name": "GitHub Trending", "date_field": "pushed_at"}, "plain": {"path": "plain.json", "name": "Plain"}}
    files = {
        "repos.json": [{"title": "hot/repo", "url": "https://example.test/hot", "created_at": "2015-03-04T00:00:00Z", "pushed_at": "2026-12-01T10:00:00Z"}],
        "plain.json": [{"title": "An article", "url": "https://example.test/a", "published_at": "2026-11-01T00:00:00Z", "pushed_at": "2015-01-01T00:00:00Z"}],
    }
    monkeypatch.setattr(routers, "load_data_from_file", lambda path: files[path])

    items = {item.title: item.published_at for item in routers._load_and_process_items(sources)}

    assert items == {"hot/repo": "2026-12-01 10:00 UTC", "An article": "2026-11-01 00:00 UTC"}  # the second source has no named field: pushed_at is not looked at


def test_the_day_a_record_was_first_seen_dates_it_when_nothing_else_does():
    """València's «en tramitación» calls: the ETL's own date, at the end of the list with the other fallbacks."""
    call = {"title": "Ayudas culturales", "first_seen_date": "2026-12-02"}
    assert SORTABLE_DATE_FIELDS[-2:] == ("first_seen_date", "date")
    assert get_sortable_date(call) == datetime(2026, 12, 2, tzinfo=UTC)
    assert get_sortable_date({**call, "published_date": "2026-11-30"}) == datetime(2026, 11, 30, tzinfo=UTC)


def test_a_month_or_a_year_alone_is_shown_as_it_came():
    """A record dated "2026-11" showed «2026-11-01 00:00 UTC», a day and an hour it never named; a date with a day is shown as before."""
    assert format_article_date({"title": "A model", "release_date": "2026-11"}) == "2026-11"
    assert format_article_date({"title": "A year", "published": "2026"}) == "2026"
    assert format_article_date({"title": "Padded", "published": " 2026-11 "}) == "2026-11"
    assert format_article_date({"title": "A day", "published": "2026-11-30"}) == "2026-11-30 00:00 UTC"
    assert format_article_date({"title": "An instant", "published": "2026-11-30T10:00:00Z"}) == "2026-11-30 10:00 UTC"
    assert format_article_date({"title": "No month", "published": "2026-13"}) == "Sin fecha"
    assert format_article_date({"title": "x"}, "pushed_at") == "Sin fecha"
