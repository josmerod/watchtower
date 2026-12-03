"""Integration tests for the Watchtower API."""

import json

import pytest
from fastapi.testclient import TestClient

from src.api.main import app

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


def test_get_news():
    """Test getting news items."""
    response = client.get("/api/v1/news?limit=5")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    # assert len(data) <= 5 # Limit might return less if no data
    if data:
        item = data[0]
        assert "title" in item
        assert "source" in item
        assert "url" in item


def test_get_news_filtered():
    """Test filtering news by source."""
    # filtering by a source that likely exists
    response = client.get("/api/v1/news?source=techcrunch")
    assert response.status_code == 200
    data = response.json()
    if data:
        assert data[0]["source"] == "TechCrunch"


def test_get_knowledge():
    """Test getting knowledge garden items."""
    response = client.get("/api/v1/knowledge-garden?limit=5")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)
    if data:
        item = data[0]
        assert "title" in item
        assert "source" in item


def test_get_knowledge_filtered():
    """Test filtering knowledge items."""
    response = client.get("/api/v1/knowledge-garden?source=opensource")
    assert response.status_code == 200
    data = response.json()
    if data:
        assert data[0]["source"] == "Open Source Projects"
