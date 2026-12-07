"""GitHub Analytics: a stamp of ours names its zone, and the dates of the source stay as they came (T-409).

No request leaves the test: the session of the ETL is doubled. The search of GitHub answers a refusal (the run then falls
back to the trending page) or a repository, and the trending page answers one repository. The addresses of the repository
are made up: no site is asked.
"""

import json
from datetime import UTC, datetime

import pytest
import requests

import src.models.base as the_base
from src.config.settings import get_settings
from src.etl.expanded import github_analytics_etl as module
from Tests.etl.clocks import madrid_clock, utc_clock

FROZEN = datetime(2026, 12, 6, 17, 5, tzinfo=UTC)  # what the clocks read: 18:05 in Madrid in December
NOW = "2026-12-06T17:05:00+00:00"  # the same instant, as a stamp of ours is written
BORN = datetime(2024, 5, 1, 10, 0, tzinfo=UTC)
CLOCKS = [madrid_clock, utc_clock]
CLOCK_IDS = ["under Madrid's clock", "under UTC's clock"]

# A repository as the search answers it: its three dates are the source's, and they come with a Z.
GITHUB_REPO = {
    "id": 1,
    "name": "somelib",
    "full_name": "someone/somelib",
    "html_url": "https://example.invalid/someone/somelib",
    "description": "A library",
    "owner": {"id": 2, "login": "someone", "type": "User"},
    "stargazers_count": 5000,
    "forks_count": 100,
    "watchers_count": 5000,
    "open_issues_count": 3,
    "language": "Python",
    "topics": ["cli"],
    "created_at": "2024-05-01T10:00:00Z",
    "updated_at": "2026-12-01T08:30:00Z",
    "pushed_at": "2026-12-05T09:00:00Z",
    "license": None,
    "size": 1024,
}
TRENDING_PAGE = '<html><body><article class="Box-row"><h2 class="h3 lh-condensed"><a href="/someone/somelib" class="Link">someone / somelib</a></h2></article></body></html>'


class _Answer:
    """What a request gets back: a status, a page or a payload."""

    def __init__(self, status_code: int, text: str = "", payload: dict | None = None) -> None:
        self.status_code, self.text, self._payload = status_code, text, payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self) -> dict:
        return self._payload or {}


class _Session:
    """The session of the ETL, doubled: the search answers what the case gives, the trending page answers one repository."""

    def __init__(self, search: _Answer) -> None:
        self.search, self.asked = search, []

    def get(self, url: str, **kwargs) -> _Answer:
        self.asked.append(url)
        return self.search if "search/repositories" in url else _Answer(200, TRENDING_PAGE)

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _isolated_root(tmp_path, monkeypatch):
    """BaseETL resolves every path from the cached settings singleton: send them all to tmp_path. No token is read."""
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)


def _etl(search: _Answer) -> module.GithubAnalyticsETL:
    etl = module.GithubAnalyticsETL(platforms=["github_search"], languages=["python"], max_retries=0)
    etl._http_session = _Session(search)
    return etl


def _saved(etl) -> list[dict]:
    return json.loads((etl.output_dir / "github_analytics_latest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("clock", CLOCKS, ids=CLOCK_IDS)
def test_the_trending_fallback_names_the_zone_of_its_own_dates_whatever_the_clock_of_the_machine(monkeypatch, clock) -> None:
    """The trending page states no date: ``created_at`` and ``updated_at`` are the clock, a stamp of ours. It names its zone in the
    record, where the model writes a date of GitHub, and under ``metadata``, where the raw repository is kept."""
    monkeypatch.setattr(module, "datetime", clock(FROZEN))
    monkeypatch.setattr(module, "utc_now", lambda: FROZEN.replace(tzinfo=None))
    etl = _etl(_Answer(403))  # the search is refused: the run falls back to the trending page

    etl.run()

    (record,) = _saved(etl)
    assert (record["metadata"]["created_at"], record["metadata"]["updated_at"]) == (NOW, NOW)
    for field in ("created_at", "updated_at"):
        assert datetime.fromisoformat(record[field]) == FROZEN
        assert record[field].endswith(("Z", "+00:00"))
    assert datetime.fromisoformat(record["scraped_at"]).tzinfo is not None  # the model's own stamp: the real clock, and it names its zone


def test_a_repository_of_the_search_keeps_the_dates_of_the_source_as_they_came(monkeypatch) -> None:
    """The three dates of the search come with a Z: they stay aware in memory and keep their zone in the file."""
    monkeypatch.setattr(module, "utc_now", lambda: FROZEN.replace(tzinfo=None))
    etl = _etl(_Answer(200, payload={"items": [GITHUB_REPO]}))

    etl.run()

    (record,) = _saved(etl)
    assert record["metadata"]["created_at"] == "2024-05-01T10:00:00Z"  # the text of the source, untouched
    for field, moment in (("created_at", BORN), ("updated_at", datetime(2026, 12, 1, 8, 30, tzinfo=UTC)), ("pushed_at", datetime(2026, 12, 5, 9, 0, tzinfo=UTC))):
        assert datetime.fromisoformat(record[field]) == moment
        assert record[field].endswith(("Z", "+00:00"))


THE_DATES = {"created_at": "2024-05-01T10:00:00Z", "updated_at": "2026-12-01T08:30:00Z", "pushed_at": "2026-12-05T09:00:00Z"}  # the three dates of GITHUB_REPO, made up


@pytest.mark.parametrize("absent", ["updated_at", "created_at"], ids=["an item with no updated_at", "an item with no created_at"])
def test_a_repository_of_the_search_whose_item_brings_no_date_keeps_none_in_it(monkeypatch: pytest.MonkeyPatch, absent: str) -> None:
    """The search documents the three dates in every item, so a real answer shows nothing: the ETL hands the model ``None`` for a date its item does not
    carry, and the model took the clock of the run in ``updated_at``. It keeps ``None`` there, and the other dates as they came: the clock is in
    ``scraped_at``, and it names its zone."""
    monkeypatch.setattr(the_base, "utc_now", lambda: FROZEN.replace(tzinfo=None))  # the clock the base's validator reads: pinned, so the field shows it if the model inherits it again
    etl = _etl(_Answer(200, payload={"items": [{key: value for key, value in GITHUB_REPO.items() if key != absent}]}))

    etl.run()

    (record,) = _saved(etl)
    assert record[absent] is None
    assert {field: record[field] for field in THE_DATES} == {**THE_DATES, absent: None}  # the other two, as the search wrote them
    assert record["scraped_at"].endswith("+00:00")


def test_the_reader_gives_a_date_as_it_came_and_the_same_instant_whatever_way_it_names_its_zone() -> None:
    """Measured and left: ``_parse_date`` reads a date as it came, aware with its zone and naive without one. The ETL compares
    it with nothing; the one subtraction is ``age_days``, on the model."""
    etl = _etl(_Answer(200))

    assert etl._parse_date("2024-05-01T10:00:00+00:00") == etl._parse_date("2024-05-01T10:00:00Z") == BORN
    assert etl._parse_date("2024-05-01T10:00:00") == BORN.replace(tzinfo=None)
    assert (etl._parse_date("not a date"), etl._parse_date(""), etl._parse_date(None)) == (None, None, None)
