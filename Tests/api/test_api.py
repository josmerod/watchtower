"""Integration tests for the Watchtower API.

The routes of ``src/api/routers.py`` are asked over doubles under ``tmp_path``: no test of this file reads the
checkout's ``data/``.
"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api import routers
from src.api.main import app
from src.api.models import UnifiedItem

client = TestClient(app)


def test_health_check():
    """Test health check endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_get_sources():
    """Test getting available sources."""
    response = client.get("/api/v1/sources")
    assert response.status_code == 200
    data = response.json()
    assert "news" in data
    assert "knowledge_garden" in data
    assert "techcrunch" in data["news"]
    assert "opensource" in data["knowledge_garden"]


def test_get_sources_serves_the_names_as_data():
    """The names are the ones the configuration holds, and the contract is written in the OpenAPI (T-295)."""
    from src.services.data_loader import ARXIV_SOURCES_CONFIG

    data = client.get("/api/v1/sources").json()
    assert data["arxiv"] == {key: value["name"] for key, value in ARXIV_SOURCES_CONFIG.items()}
    description = app.openapi()["paths"]["/api/v1/sources"]["get"]["description"]
    assert "names are data" in description
    assert "translates" in description


def test_the_alphaxiv_feed_is_served_under_its_key(monkeypatch, tmp_path):
    """T-355: the file the ETL writes is served by its source key, under the feed's name (a fixture file: never the real ``data/``)."""
    from src.services import data_loader

    path = tmp_path / "alphaxiv_trending_latest.json"
    path.write_text(json.dumps([{"title": "A trending paper", "link": "https://www.alphaxiv.org/abs/2611.41696", "published": "2026-11-30T17:31:59.000Z", "source": "alphaxiv_trending"}]), encoding="utf-8")
    monkeypatch.setitem(data_loader.ARXIV_SOURCES_CONFIG, "alphaxiv_trending", {"path": str(path), "name": "alphaXiv Trending"})
    response = client.get("/api/v1/arxiv", params={"source": "alphaxiv_trending"})
    assert response.status_code == 200
    assert [(item["title"], item["url"], item["source"], item["category"], item["published_at"]) for item in response.json()] == [
        ("A trending paper", "https://www.alphaxiv.org/abs/2611.41696", "alphaXiv Trending", "alphaxiv_trending", "2026-11-30 17:31 UTC")
    ]


# --- The routes that read the sources of ``data_loader``: JSON doubles under ``tmp_path`` (T-435) ---
#
# ``/api/v1/news`` and ``/api/v1/knowledge-garden`` read every entry of their configuration, and its paths are the
# checkout's ``data/``. These four tests asked them and asserted inside ``if data:``: without ``data/`` they passed
# having checked nothing, and with it they checked whatever the ETLs had left. The rows come from doubles now: the
# route looks its configuration up in ``routers`` at every call, and for the test that name is bound to a dict of
# two JSON files under ``tmp_path``, so no path under ``data/`` is left for it to read. Each file is registered by
# its path and its name, as ``test_the_alphaxiv_feed_is_served_under_its_key`` registers its own.

# The keys every answer of these two routes promises: the fields of its model.
PROMISED = set(UnifiedItem.model_fields)


def _double(key: str, name: str, *moments: str) -> dict:
    """A source's double: the key it is asked by, the name the configuration gives it, and its posts, each a moment in UTC."""
    return {"key": key, "name": name, "posts": [(f"{name} {number}", moment) for number, moment in enumerate(moments, 1)]}


# Newest first, as the ETLs write them. The source that comes second in the configuration holds the newest of all:
# the route answers in the order of the configuration, not as a merge by date.
TECHCRUNCH = _double("techcrunch", "TechCrunch", "2026-12-05 10:00", "2026-12-04 09:30", "2026-12-03 08:00")
VENTUREBEAT = _double("venturebeat", "VentureBeat", "2026-12-06 12:00", "2026-12-06 11:00")
OPENSOURCE = _double("opensource", "Open Source Projects", "2026-12-05 10:00", "2026-12-04 09:30", "2026-12-03 08:00")
LOBSTERS = _double("lobsters", "Lobsters", "2026-12-06 12:00", "2026-12-06 11:00")


def _file(source: dict) -> list[dict]:
    """The JSON the ETL of a source writes: a title, an address (made up) and an ISO stamp that names its zone."""
    return [{"title": title, "link": f"https://example.invalid/{source['key']}/{number}", "published": f"{moment.replace(' ', 'T')}:00Z"} for number, (title, moment) in enumerate(source["posts"], 1)]


def _served(source: dict) -> list[tuple]:
    """What the route promises from a source: each post under the name of the configuration, its moment said in UTC."""
    return [(title, f"https://example.invalid/{source['key']}/{number}", source["name"], f"{moment} UTC", source["key"]) for number, (title, moment) in enumerate(source["posts"], 1)]


def _rows(data: list[dict]) -> list[tuple]:
    """Each item as the tuple its fields name, in the order of the model."""
    return [(item["title"], item["url"], item["source"], item["published_at"], item["category"]) for item in data]


def _sources(root: Path, *doubles: dict) -> dict:
    """A configuration of doubles: one JSON file under ``root`` per source, registered by its path and its name."""
    sources = {}
    for source in doubles:
        path = root / f"{source['key']}_latest.json"
        path.write_text(json.dumps(_file(source)), encoding="utf-8")
        sources[source["key"]] = {"path": str(path), "name": source["name"]}
    return sources


@pytest.fixture
def news_doubles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The news configuration for one test: ``techcrunch`` with three posts and ``venturebeat`` with two."""
    monkeypatch.setattr(routers, "NEWS_SOURCES_CONFIG", _sources(tmp_path, TECHCRUNCH, VENTUREBEAT))


@pytest.fixture
def garden_doubles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The garden configuration for one test: ``opensource`` with three items and ``lobsters`` with two."""
    monkeypatch.setattr(routers, "KNOWLEDGE_SOURCES_CONFIG", _sources(tmp_path, OPENSOURCE, LOBSTERS))


def test_get_news(news_doubles: None):
    """Every news source in the order of the configuration, with the keys ``UnifiedItem`` promises."""
    response = client.get("/api/v1/news")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 5
    assert all(set(item) == PROMISED for item in data)
    assert _rows(data) == _served(TECHCRUNCH) + _served(VENTUREBEAT)
    # The cap cuts the answer of every source together: the three are the first source's, all of it.
    assert [item["title"] for item in client.get("/api/v1/news", params={"limit": 3}).json()] == ["TechCrunch 1", "TechCrunch 2", "TechCrunch 3"]


def test_get_news_filtered(news_doubles: None) -> None:
    """Only the posts of the source asked for, under the name the configuration gives it."""
    response = client.get("/api/v1/news", params={"source": "techcrunch"})
    assert response.status_code == 200
    assert _rows(response.json()) == _served(TECHCRUNCH)
    assert _rows(client.get("/api/v1/news", params={"source": "venturebeat"}).json()) == _served(VENTUREBEAT)
    # A source that is not configured is not an error: an empty list.
    response = client.get("/api/v1/news", params={"source": "nosuchsource"})
    assert (response.status_code, response.json()) == (200, [])


def test_get_knowledge(garden_doubles: None) -> None:
    """Every source of the garden in the order of the configuration, with the keys ``UnifiedItem`` promises."""
    response = client.get("/api/v1/knowledge-garden")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 5
    assert all(set(item) == PROMISED for item in data)
    assert _rows(data) == _served(OPENSOURCE) + _served(LOBSTERS)
    assert [item["title"] for item in client.get("/api/v1/knowledge-garden", params={"limit": 3}).json()] == ["Open Source Projects 1", "Open Source Projects 2", "Open Source Projects 3"]


def test_get_knowledge_filtered(garden_doubles: None) -> None:
    """Only the items of the source asked for, under the name the configuration gives it."""
    response = client.get("/api/v1/knowledge-garden", params={"source": "opensource"})
    assert response.status_code == 200
    assert _rows(response.json()) == _served(OPENSOURCE)
    assert _rows(client.get("/api/v1/knowledge-garden", params={"source": "lobsters"}).json()) == _served(LOBSTERS)
    response = client.get("/api/v1/knowledge-garden", params={"source": "nosuchsource"})
    assert (response.status_code, response.json()) == (200, [])
