"""What every ETL test shares."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from src.config.settings import get_settings


@pytest.fixture(autouse=True)
def _isolated_data_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate every BaseETL write into pytest's tmp_path, as Tests/etl/test_base_etl.py does since T-108.

    BaseETL resolves its directories, its checkpoints and its run summaries from the cached settings singleton, and it
    makes the folders when the ETL is built: a test that builds one without this fixture leaves empty folders under
    ``data/`` of the checkout, which the guard of ``Tests/conftest.py`` fails (T-218). Every test under ``Tests/etl/``
    gets it from here: the first push of wave 6 was stopped by two files that had no copy of their own. The
    circuit-breaker state of the isolated root is cleared before each test so that a failure in one cannot skip the next.
    """
    monkeypatch.setattr(get_settings(), "project_root", str(tmp_path))
    for cb_file in (tmp_path / "data").glob("*/circuit_breaker.json"):
        cb_file.unlink(missing_ok=True)
    yield
