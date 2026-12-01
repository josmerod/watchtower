"""The API serves no price data (T-251, decision of the user of 2026-12-01).

The tab «Precios» is private: it is not on the public page. The API is public, so nothing of the price watch may
come out of it — no route, and nothing a route reads may live under ``price_watch/``. This pins it: a route or a
source config that brings the prices in fails here. Fixtures only.
"""

import json

from src.api.main import app as api_app
from src.services import data_loader


def test_no_api_route_is_about_prices() -> None:
    paths = sorted({getattr(route, "path", "") for route in api_app.routes})

    assert paths
    assert not [path for path in paths if "price" in path.lower()], "the API is public: the price watch stays out of it"


def test_nothing_the_api_reads_lives_under_price_watch() -> None:
    configs = {name: value for name, value in vars(data_loader).items() if name.endswith("_SOURCES_CONFIG")}

    assert len(configs) >= 10  # every category of the API reads one of these
    offending = [name for name, value in configs.items() if "price_watch" in json.dumps(value, default=str)]
    assert offending == [], offending
