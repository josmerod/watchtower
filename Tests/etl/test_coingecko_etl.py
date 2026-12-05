"""Unit tests for the CoinGecko markets ETL (T-043): a run that reads nothing fails instead of exiting 0.

Until T-362 / T-363 a failed request was logged and answered with an empty list, so the ``@with_retry`` retries
never happened and the cycle printed ``SUCCESS`` while the source was dead. No test reaches CoinGecko:
``requests.get`` is faked and the project root is ``tmp_path``.
"""

import json
from pathlib import Path

import pytest
import tenacity

from src.etl.markets import coingecko_etl as etl

PREVIOUS = b'[{"id": "yesterday"}]\n'  # the file of the last good run, byte for byte

COIN = {
    "id": "bitcoin",
    "symbol": "btc",
    "name": "Bitcoin",
    "market_cap_rank": 1,
    "current_price": 79868,
    "market_cap": 1602656104942,
    "total_volume": 30509341580,
    "price_change_percentage_24h_in_currency": 2.105,
    "price_change_percentage_7d_in_currency": -1.2,
}


class _Response:
    """A well-formed answer of the API: its JSON payload."""

    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _no_wait(monkeypatch):
    """The shared retry policy waits between attempts; not in a test."""
    monkeypatch.setattr(etl.fetch_markets.retry, "wait", tenacity.wait_none())


def _answer(monkeypatch, handler):
    """Make ``requests.get`` call ``handler`` and return the list of the attempts."""
    attempts = []

    def get(url, **kwargs):
        attempts.append(url)
        return handler(url, **kwargs)

    monkeypatch.setattr(etl.requests, "get", get)
    return attempts


def _with_previous_file(root: Path) -> Path:
    """The last good run under the temporary root; nothing else was ever written there."""
    path = root / "data" / "markets" / "coingecko_latest.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(PREVIOUS)
    return path


def _files(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_a_failed_request_fails_the_run_keeps_the_previous_file_and_is_tried_four_times(monkeypatch, tmp_path):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)

    def refusing(url, **kwargs):
        raise etl.requests.ConnectionError("connection refused")

    attempts = _answer(monkeypatch, refusing)

    with pytest.raises(etl.requests.ConnectionError, match="connection refused"):
        etl.main()

    assert len(attempts) == 4  # 1 + the 3 retries of @with_retry: real now that the error propagates
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before  # no dated copy of a failure, no empty file


@pytest.mark.parametrize("coins", [[], [{"name": "ghost"}]], ids=["no coins", "coins without an id"])
def test_an_answer_without_coins_fails_the_run_and_keeps_the_previous_file(monkeypatch, tmp_path, coins):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    previous = _with_previous_file(tmp_path)
    before = _files(tmp_path)
    _no_wait(monkeypatch)
    attempts = _answer(monkeypatch, lambda url, **kwargs: _Response(coins))

    with pytest.raises(RuntimeError, match="CoinGecko markets ETL read nothing"):
        etl.main()

    assert len(attempts) == 1  # a well-formed answer is not retried: there is nothing to wait for
    assert previous.read_bytes() == PREVIOUS
    assert _files(tmp_path) == before


def test_a_source_with_coins_is_saved_as_before(monkeypatch, tmp_path):
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))
    _answer(monkeypatch, lambda url, **kwargs: _Response([COIN]))

    etl.main()

    latest = tmp_path / "data" / "markets" / "coingecko_latest.json"
    saved = json.loads(latest.read_text(encoding="utf-8"))
    assert [record["id"] for record in saved] == ["bitcoin"] and saved[0]["symbol"] == "BTC" and saved[0]["rank"] == 1
    (dated,) = [path for path in latest.parent.glob("coingecko_2*.json")]
    assert json.loads(dated.read_text(encoding="utf-8")) == saved  # the snapshot of the same run
