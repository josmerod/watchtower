"""The CORS defaults of the API name no address of any network (T-115).

The repository is public, and the default list used to carry two addresses of the user's network. The user does not
open the dashboard by address, so ``localhost`` and the public dashboard are the only default origins; anything
else goes through ``WATCHTOWER_API__CORS_ORIGINS`` in his own ``.env``.
"""

import re

from src.config.models import APIConfig
from src.config.settings import Settings

PUBLIC_DASHBOARD = "https://watchtower.josmerod.es"
AN_ADDRESS = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")


def test_the_default_origins_are_localhost_and_the_public_dashboard() -> None:
    assert APIConfig().cors_origins == ["http://localhost:45714", "http://localhost:7780", PUBLIC_DASHBOARD]


def test_no_default_origin_carries_an_address() -> None:
    origins = APIConfig().cors_origins

    assert not [origin for origin in origins if AN_ADDRESS.search(origin)], origins


def test_the_environment_decides_the_origins(monkeypatch) -> None:
    monkeypatch.setenv("WATCHTOWER_API__CORS_ORIGINS", '["http://tower:7780", "https://example.invalid"]')

    assert Settings(_env_file=None).api.cors_origins == ["http://tower:7780", "https://example.invalid"]
