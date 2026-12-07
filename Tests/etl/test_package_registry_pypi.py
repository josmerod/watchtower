"""Package Registry: PyPI is asked for packages that exist, by their names (T-469).

``_fetch_pypi()`` asked the JSON API of PyPI for each of the eight keywords as if each were a package: seven answered, and
a homonym answered for a keyword that is no Python package. PyPI is asked now for a list of real names of packages
(``PYPI_PACKAGES``), one request each, as many as ``max_packages_per_registry`` allows. A name PyPI does not hold answers
404: one WARNING names the package and the run goes on, where the old branch said nothing.

No request leaves the test: the session of the ETL is doubled, and the double reads the name out of the path asked. The
addresses of the rows are made up (``https://example.invalid/...``); the shape of an answer is PyPI's.
"""

import logging
from typing import Any
from urllib.parse import urlsplit

import pytest
import requests

from src.etl.expanded import package_registry_etl as module

VERSION = "9.9.9"  # what the double answers: tells a row of the double from any other
UPLOADED = "2026-11-01T08:30:00.000000Z"


def _json_of(name: str) -> dict[str, Any]:
    """The JSON API of PyPI for one package, made up: its name, one version and the file of that version."""
    return {
        "info": {"name": name, "version": VERSION, "summary": f"A made-up package called {name}", "package_url": f"https://example.invalid/projects/{name}/"},  # made up
        "releases": {VERSION: [{"upload_time_iso_8601": UPLOADED}]},
    }


class _Answer:
    """What a request gets back: a status and, when it is 200, a payload."""

    def __init__(self, status_code: int, payload: dict[str, Any] | None = None) -> None:
        self.status_code, self._payload = status_code, payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"made-up status {self.status_code}")  # the class the library raises; the message names no address

    def json(self) -> dict[str, Any]:
        assert self._payload is not None
        return self._payload


class _Session:
    """The session of the ETL, doubled: each name asked is answered with the JSON of a package of that name, but the names of ``missing``, which answer 404."""

    def __init__(self, missing: set[str] | None = None) -> None:
        self.asked: list[str] = []
        self.missing = missing or set()

    def get(self, url: str, **kwargs: Any) -> _Answer:
        name = urlsplit(url).path.split("/")[2]  # ``/pypi/<name>/json``
        self.asked.append(name)
        if name in self.missing:
            return _Answer(404)
        return _Answer(200, _json_of(name))


def _etl(**kwargs: Any) -> tuple[module.PackageRegistryETL, _Session]:
    """An ETL on a doubled session: no request leaves, and nothing is run but the method a test asks for."""
    etl = module.PackageRegistryETL(max_retries=0, **kwargs)
    session = _Session()
    etl._http_session = session
    return etl, session


def _warnings(caplog: pytest.LogCaptureFixture, etl: module.PackageRegistryETL) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == etl.logger.name and record.levelno == logging.WARNING]


def test_each_package_of_the_list_is_asked_once_and_read() -> None:
    """The default list: one request per name, and one row per name, in the order of the list."""
    etl, session = _etl()

    rows = etl._fetch_pypi()

    assert session.asked == list(module.PYPI_PACKAGES)
    assert [row["package_id"] for row in rows] == [f"pypi_{name}" for name in module.PYPI_PACKAGES]


def test_the_list_is_eight_distinct_names_in_the_lower_case_pypi_asks_for() -> None:
    """Eight names, as the keywords were eight: as many requests per run as before."""
    assert len(module.PYPI_PACKAGES) == 8
    assert len(set(module.PYPI_PACKAGES)) == 8
    assert all(name == name.lower() and " " not in name for name in module.PYPI_PACKAGES)


def test_no_more_names_are_asked_than_the_registry_may_give() -> None:
    """``max_packages_per_registry`` caps the list as it capped the keywords: the first names, and no request for the rest."""
    etl, session = _etl(max_packages_per_registry=3)

    rows = etl._fetch_pypi()

    assert session.asked == list(module.PYPI_PACKAGES[:3])
    assert len(rows) == 3


def test_a_name_the_etl_is_given_is_asked_for(caplog: pytest.LogCaptureFixture) -> None:
    """A list of the caller's own: asked for as it is, so that a test can name one package."""
    etl, session = _etl(pypi_packages=["harbor"])

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        rows = etl._fetch_pypi()

    assert session.asked == ["harbor"]
    assert _warnings(caplog, etl) == []
    assert rows == [
        {
            "package_id": "pypi_harbor",
            "name": "harbor",
            "registry": "pypi",
            "url": "https://example.invalid/projects/harbor/",
            "description": "A made-up package called harbor",
            "version": VERSION,
            "versions_count": 1,
            "author_name": None,
            "author_email": None,
            "keywords": [],
            "language": "Python",
            "license": None,
            "repository_url": None,
            "homepage_url": None,
            "published_at": UPLOADED,
        }
    ]


def test_a_name_pypi_does_not_hold_is_said_once_and_the_rest_is_read(caplog: pytest.LogCaptureFixture) -> None:
    """A 404 is not the silence it was: one WARNING names the package, the run goes on, and the other rows are read."""
    gone = module.PYPI_PACKAGES[3]
    etl = module.PackageRegistryETL(max_retries=0)
    session = _Session(missing={gone})
    etl._http_session = session

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        rows = etl._fetch_pypi()

    assert gone in session.asked  # asked for, as every name of the list
    assert [row["name"] for row in rows] == [name for name in module.PYPI_PACKAGES if name != gone]
    assert _warnings(caplog, etl) == [f"PyPI has no package named {gone}: it is left out of this run"]


def test_any_other_status_fails_the_registry_as_before() -> None:
    """A 404 alone is a package left out: a 500 of PyPI is raised to ``extract()``, which fails the registry and says so."""
    etl = module.PackageRegistryETL(max_retries=0, pypi_packages=["harbor"])

    class _Refusing:
        def get(self, url: str, **kwargs: Any) -> _Answer:
            return _Answer(500)

    etl._http_session = _Refusing()

    with pytest.raises(requests.HTTPError, match="made-up status 500"):
        etl._fetch_pypi()
