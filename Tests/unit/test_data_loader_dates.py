"""T-307: the date a record is shown by when the source's own name for it is none of the usual ones.

``get_sortable_date`` tries a fixed list of fields in order; a source names the one that dates its records
through ``date_field`` in its registry. Pure helpers only: no files, no network.

T-409 adds the file of both kinds of stamp: from now on a file mixes the rows a run kept from the one before,
written without their zone, with the ones it rebuilt through a model, written with it. The addresses of the
fixtures are https://example.invalid/… and nothing is requested.
"""

import json
from datetime import UTC, datetime

import pytest

from src.api import routers
from src.config.settings import get_settings
from src.etl.expanded.package_registry_etl import PackageRegistryETL
from src.services.data_loader import EXPANDED_SOURCES_CONFIG, SORTABLE_DATE_FIELDS, format_article_date, get_sortable_date, load_data_from_file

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


def test_the_registries_that_name_the_field_that_dates_their_records():
    """Which sources name a field, and which name none: the others are dated by the usual fields in their order."""
    named = {key: config["date_field"] for key, config in EXPANDED_SOURCES_CONFIG.items() if "date_field" in config}

    assert named == {"github_analytics": "pushed_at", "stackexchange": "last_activity_at", "package_registry": "updated_at", "kaggle": "last_updated"}


def test_the_unified_item_says_the_last_push_of_a_repository(monkeypatch):
    sources = {"github_analytics": {"path": "repos.json", "name": "GitHub Trending", "date_field": "pushed_at"}, "plain": {"path": "plain.json", "name": "Plain"}}
    files = {
        "repos.json": [{"title": "hot/repo", "url": "https://example.test/hot", "created_at": "2015-03-04T00:00:00Z", "pushed_at": "2026-12-01T10:00:00Z"}],
        "plain.json": [{"title": "An article", "url": "https://example.test/a", "published_at": "2026-11-01T00:00:00Z", "pushed_at": "2015-01-01T00:00:00Z"}],
    }
    monkeypatch.setattr(routers, "load_data_from_file", lambda path: files[path])

    items = {item.title: item.published_at for item in routers._load_and_process_items(sources)}

    assert items == {"hot/repo": "2026-12-01 10:00 UTC", "An article": "2026-11-01 00:00 UTC"}  # the second source has no named field: pushed_at is not looked at


# --- The package registry: one name for three registries ------------------------------------------------------------------
# A record as the ETL of the registry builds it (its builder on the raw record of a fetcher: no run, no request): the dates the source
# brings, and ``None`` in the others (``Tests/etl/test_package_registry_stamps.py`` says what each fetcher reads). Everything is made up.
RAW_PACKAGES = {
    "crates_io": {"package_id": "crates_madeup", "name": "madeup-crate", "registry": "crates_io", "url": "https://example.invalid/crates/madeup-crate", "created_at": "2019-05-01T10:00:00Z", "updated_at": "2026-12-05T18:30:00Z"},  # made up
    "npm": {"package_id": "npm_madeup", "name": "madeup-package", "registry": "npm", "url": "https://example.invalid/packages/madeup-package", "published_at": "2026-12-04T09:15:00Z"},  # made up
    "pypi": {"package_id": "pypi_madeup", "name": "madeup-lib", "registry": "pypi", "url": "https://example.invalid/projects/madeup-lib", "published_at": "2026-12-04T09:15:00Z"},  # made up
}
RELEASE = "2026-12-04 09:15 UTC"
DATED_BY = {"crates_io": "2026-12-05 18:30 UTC", "npm": RELEASE, "pypi": RELEASE}


@pytest.fixture
def root_under_tmp(tmp_path, monkeypatch):
    """An ETL built in the test makes its folders under ``tmp_path``: ``BaseETL`` reads the root of the settings and makes them when it is built, and no conftest of ``Tests/unit`` redirects it
    (``Tests/etl/conftest.py`` does it for every test under ``Tests/etl/``)."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))


def record_of(registry: str) -> dict:
    """The record the ETL writes for the made-up package of ``registry``: its builder, dumped as ``load`` dumps it."""
    etl = PackageRegistryETL(registries=[registry], keywords=["made-up"], max_packages_per_registry=1, max_retries=0)
    return etl._transform_package(RAW_PACKAGES[registry]).model_dump(mode="json")


@pytest.mark.parametrize("registry", list(RAW_PACKAGES), ids=list(RAW_PACKAGES))
def test_the_unified_item_dates_a_package_by_what_its_registry_says_of_it(monkeypatch, root_under_tmp, registry):
    """Through the API, with the registry as it is configured: a crate by its update, and no longer by the day it was created; a package of npm or of PyPI by its release,
    the reader going on to ``published_at`` because the record carries ``None`` in ``updated_at``."""
    record = record_of(registry)
    monkeypatch.setattr(routers, "load_data_from_file", lambda path: [record])

    (item,) = routers._load_and_process_items(EXPANDED_SOURCES_CONFIG, "package_registry")

    assert (record["updated_at"] is None) == (registry in ("npm", "pypi"))  # no fetcher builds a record with the two dates
    assert (item.title, item.published_at) == (RAW_PACKAGES[registry]["name"], DATED_BY[registry])


def test_a_record_carrying_both_kinds_of_date_is_dated_by_its_update(root_under_tmp):
    """The limit of the single name, as the entry of the registry states it. No fetcher builds such a record; a file written before ``PackageModel`` kept ``None`` in
    ``updated_at`` held every row of npm and of PyPI with the clock of the run in it, next to ``published_at``, until a run of the ETL rewrote the file."""
    old_row = {**record_of("npm"), "updated_at": "2026-07-22T11:22:31.799121"}  # our clock as a dump wrote it then: without its zone
    named = EXPANDED_SOURCES_CONFIG["package_registry"].get("date_field")

    assert format_article_date(old_row, named) == "2026-07-22 11:22 UTC"  # by the update, under the single name
    assert format_article_date(old_row) == RELEASE  # by the release, under the usual order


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


# --- A file of both kinds of stamp (T-409) --------------------------------------------------------------------------
# ``updated_at`` is the seventh field the reader tries: these records are dated by it alone. The same five instants,
# each file saying them its way: all with a zone, all without, and MIXED, with ``Z`` and a fraction among them.
STAMP_FILES = {
    "all with a zone": ["2026-11-26T23:30:00+00:00", "2026-11-28T12:20:00Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00+00:00", None],
    "all without": ["2026-11-26T23:30:00", "2026-11-28T12:20:00", "2026-11-27T00:30:00.500000", "2026-11-25T09:00:00", None],
    "MIXED": ["2026-11-26T23:30:00", "2026-11-28T12:20:00Z", "2026-11-27T00:30:00.500000+00:00", "2026-11-25T09:00:00", None],
}
NEWEST_FIRST = ["Item 1", "Item 2", "Item 0", "Item 3", "Item 4"]
SHOWN = ["2026-11-28 12:20 UTC", "2026-11-27 00:30 UTC", "2026-11-26 23:30 UTC", "2026-11-25 09:00 UTC", "Sin fecha"]


@pytest.mark.parametrize("stamps", STAMP_FILES.values(), ids=list(STAMP_FILES))
def test_a_file_dates_its_records_by_updated_at_whichever_way_they_say_it(tmp_path, stamps) -> None:
    """Loaded, sorted as the tabs sort, and shown: one instant answers the same for the three ways of saying it."""
    rows = [{"title": f"Item {index}", "url": f"https://example.invalid/{index}", "updated_at": stamp} for index, stamp in enumerate(stamps)]
    path = tmp_path / "records.json"
    path.write_text(json.dumps(rows), encoding="utf-8")

    records = load_data_from_file(str(path))
    records.sort(key=get_sortable_date, reverse=True)

    assert [record["title"] for record in records] == NEWEST_FIRST
    assert [format_article_date(record) for record in records] == SHOWN


def test_updated_at_is_the_seventh_field_the_reader_tries() -> None:
    assert SORTABLE_DATE_FIELDS[6] == "updated_at"


def test_a_record_holding_the_moment_itself_is_dated_the_same_whichever_clock_it_keeps() -> None:
    """A model's field hands a ``datetime``: aware next to naive, each is read as the instant it names."""
    aware = {"title": "aware", "updated_at": datetime(2026, 11, 28, 12, 20, tzinfo=UTC)}
    naive = {"title": "naive", "updated_at": datetime(2026, 11, 27, 12, 20)}
    both = [naive, aware]

    assert sorted(both, key=get_sortable_date, reverse=True) == [aware, naive]
    assert get_sortable_date(aware) == get_sortable_date({"updated_at": "2026-11-28T12:20:00Z"}) == get_sortable_date({"updated_at": "2026-11-28 12:20:00"})
    assert get_sortable_date(naive) == get_sortable_date({"updated_at": "2026-11-27T12:20:00+00:00"})
