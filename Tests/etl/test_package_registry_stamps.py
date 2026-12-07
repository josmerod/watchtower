"""Package Registry: a package keeps the dates of its registry, or none, and the clock of the run is in ``scraped_at`` alone.

No request leaves the test: the session of the ETL is doubled, and every address of the fixtures is made up
(``https://example.invalid/...``); only the shape of each answer is the registry's.

Registry by registry, as the three fetchers read their answer:

- npm: the search is asked, and its answer is read for ``package.date``, the publish time of the latest version, which goes
  to ``published_at``. No creation or update date is read: the record never carries one.
- PyPI: the JSON of one package is asked; the upload time of the latest release goes to ``published_at``. No creation or
  update date is read either.
- crates.io: ``created_at`` and ``updated_at`` of each crate are read when the answer carries them, and the record keeps
  them with their zone.

Until the model declared its own validator, a record with no update date took the clock of the run in ``updated_at``,
and a dump wrote it without its zone: the 87 packages of the cycle of 2026-12-06 in production (80 of npm and 7 of PyPI;
crates.io gave none). The clock is pinned here where the inherited validator read it, so that were it to land, it would
be ``NOW``.
"""

import json
from datetime import datetime

import pytest

import src.models.base as the_base
from src.etl.expanded import package_registry_etl as module

NOW = datetime(2026, 12, 6, 22, 43, 51)  # the clock of the models, pinned: the hour of the cycle production ran
KEYWORD = "made-up"  # one keyword: one request per registry
DATES = ("created_at", "updated_at", "published_at")

# The answers, made up. Their shape is what each registry answers; the values are not.
NPM = {
    "objects": [
        {
            "package": {
                "name": "lantern",
                "version": "2.0.0",
                "description": "A made-up package",
                "keywords": ["made"],
                "date": "2026-11-01T08:30:00.123Z",
                "links": {"npm": "https://example.invalid/packages/lantern"},  # made up
                "publisher": {"username": "someone"},
            },
            "score": {"detail": {"popularity": 0.9, "quality": 0.8}},
        }
    ]
}
PYPI = {
    "info": {
        "name": "harbor",
        "version": "3.1.0",
        "summary": "Another made-up package",
        "package_url": "https://example.invalid/projects/harbor/",  # made up
        "project_urls": {"Source": "https://example.invalid/repos/harbor", "Homepage": "https://example.invalid/harbor"},  # made up
        "author": "Someone",
        "keywords": "made up",
        "license": "MIT",
    },
    "releases": {
        "3.1.0": [{"upload_time_iso_8601": "2026-10-20T10:00:00.000000Z"}],
        "3.0.0": [{"upload_time_iso_8601": "2026-01-02T03:04:05.000000Z"}],
    },
}
CRATES = {
    "crates": [
        {
            "id": "cinder",
            "description": "A third made-up package",
            "max_version": "1.2.0",
            "downloads": 50,
            "recent_downloads": 5,
            "repository": "https://example.invalid/repos/cinder",  # made up
            "created_at": "2016-10-09T07:26:19.280421Z",
            "updated_at": "2026-11-20T15:17:03.123456Z",
        },
        {"id": "meadow", "description": "A fourth, that the answer dates in no way", "max_version": "0.1.0", "downloads": 5},
    ]
}
ANSWERS = {"npm": NPM, "pypi": PYPI, "crates_io": CRATES}

# What each registry gives of the three dates, by package: what the record must hold.
GIVES = {
    "npm": {"lantern": {"created_at": None, "updated_at": None, "published_at": "2026-11-01T08:30:00.123000Z"}},  # a dump writes the fraction with six digits
    "pypi": {"harbor": {"created_at": None, "updated_at": None, "published_at": "2026-10-20T10:00:00Z"}},
    "crates_io": {
        "cinder": {"created_at": "2016-10-09T07:26:19.280421Z", "updated_at": "2026-11-20T15:17:03.123456Z", "published_at": None},
        "meadow": {"created_at": None, "updated_at": None, "published_at": None},
    },
}
THE_PATH = {"npm": "/-/v1/search", "pypi": "/pypi/", "crates_io": "/api/v1/crates"}  # how each request is told apart, without its host


class _Answer:
    """What a request gets back: a status and a payload."""

    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self.status_code, self._payload = status_code, payload

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._payload


class _Session:
    """The session of the ETL, doubled: each registry's request is answered with the payload of the case."""

    def __init__(self, answers: dict[str, dict]) -> None:
        self.answers, self.asked = answers, []

    def get(self, url: str, **kwargs) -> _Answer:
        self.asked.append(url)
        for registry, fragment in THE_PATH.items():
            if fragment in url:
                return _Answer(self.answers[registry])
        raise AssertionError(f"no registry answers this request: {THE_PATH}")

    def close(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _the_clock_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The clock of the base's validator: the run's own stamps (``scraped_at``, the name of the dated copy) keep the real one."""
    monkeypatch.setattr(the_base, "utc_now", lambda: NOW)


def _run(registries: list[str]) -> tuple[list[dict], list[dict]]:
    """A run of the ETL on the answers of ``registries``: what the latest file holds and what the dated copy holds. Nothing leaves the test: the double answered one request per registry (PyPI is asked for one package by its name, T-469)."""
    etl = module.PackageRegistryETL(registries=registries, keywords=[KEYWORD], pypi_packages=["harbor"], max_packages_per_registry=10, max_retries=0)
    session = _Session(ANSWERS)
    etl._http_session = session

    etl.run()

    assert len(session.asked) == len(registries), session.asked
    latest = etl.output_dir / "packages_latest.json"
    (dated,) = [path for path in etl.output_dir.glob("packages_2*.json")]
    return json.loads(latest.read_text(encoding="utf-8")), json.loads(dated.read_text(encoding="utf-8"))


def _dates(records: list[dict]) -> dict[str, dict[str, object]]:
    return {record["name"]: {name: record[name] for name in DATES} for record in records}


@pytest.mark.parametrize("registry", list(GIVES))
def test_what_a_registry_gives_of_the_dates_is_what_the_record_holds(registry: str) -> None:
    """npm and PyPI give the record no creation or update date: both stay ``None``, and the clock does not fill the gap. crates.io gives both, with their zone."""
    records, _ = _run([registry])

    assert _dates(records) == GIVES[registry]


def _without_a_zone(records: list[dict]) -> list[tuple[str, str, object]]:
    """Every stamp under the two dates that names no zone: our clock, were it still to land there."""
    return [(record["name"], name, record[name]) for record in records for name in ("created_at", "updated_at") if record[name] is not None and not str(record[name]).endswith(("Z", "+00:00"))]


def test_the_run_leaves_no_clock_of_ours_in_the_two_dates_of_any_package() -> None:
    """The three registries in one run: under ``created_at`` and ``updated_at`` there is a date of the registry, with its zone, or nothing; never our clock without it."""
    records, dated = _run(list(GIVES))

    assert len(records) == 4
    assert dated == records
    assert _without_a_zone(records) == []
    assert all(record["scraped_at"].endswith("+00:00") for record in records)  # the stamp of ours is here, and it names its zone
    assert all(record["updated_at"] != NOW.isoformat() for record in records)
