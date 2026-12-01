"""The garden route pages through the whole garden (T-246).

The sources of the garden add up to more records than ``limit`` allows, and the route without a filter served the
first ``limit`` of them in the order of the configuration: the sources after that point were reachable only with
``?source=``. ``offset`` pages through the rest. Fixtures only: three sources are served from memory, no file is read.
"""

import pytest
from fastapi.testclient import TestClient

from src.api import routers
from src.api.main import app

client = TestClient(app)
ROUTE = "/api/v1/knowledge-garden"
SOURCES = {"alpha": {"name": "Alpha", "path": "alpha.json"}, "beta": {"name": "Beta", "path": "beta.json"}, "gamma": {"name": "Gamma", "path": "gamma.json"}}
COUNTS = {"alpha": 3, "beta": 2, "gamma": 4}  # nine items, gamma last
FILES = {f"{key}.json": [{"title": f"{key} {number}", "url": f"https://example.invalid/{key}/{number}"} for number in range(count)] for key, count in COUNTS.items()}
EVERY_TITLE = [f"{key} {number}" for key, count in COUNTS.items() for number in range(count)]


@pytest.fixture(autouse=True)
def _a_garden_in_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(routers, "KNOWLEDGE_SOURCES_CONFIG", SOURCES)
    monkeypatch.setattr(routers, "load_data_from_file", lambda path: FILES[path])


def _titles(**params: object) -> list[str]:
    response = client.get(ROUTE, params=params)

    assert response.status_code == 200, response.text
    return [item["title"] for item in response.json()]


def test_without_a_window_the_whole_garden() -> None:
    assert _titles() == EVERY_TITLE


def test_a_page_and_the_one_after_it() -> None:
    assert _titles(limit=4) == EVERY_TITLE[:4]
    assert _titles(limit=4, offset=4) == EVERY_TITLE[4:8]


def test_the_last_source_is_reachable() -> None:
    pages = [_titles(limit=5, offset=offset) for offset in (0, 5, 9)]

    assert pages == [EVERY_TITLE[:5], EVERY_TITLE[5:], []]
    assert pages[1][-1] == "gamma 3"


def test_a_source_of_its_own_pages_too() -> None:
    assert _titles(source="gamma", limit=3) == ["gamma 0", "gamma 1", "gamma 2"]
    assert _titles(source="gamma", limit=3, offset=3) == ["gamma 3"]


def test_an_offset_past_the_end_is_an_empty_page() -> None:
    assert _titles(offset=50) == []


def test_an_offset_never_goes_backwards() -> None:
    response = client.get(ROUTE, params={"offset": -1})

    assert response.status_code == 422


def test_the_schema_advertises_the_window() -> None:
    operation = client.get("/openapi.json").json()["paths"][ROUTE]["get"]

    assert {parameter["name"] for parameter in operation["parameters"]} == {"source", "limit", "offset"}
