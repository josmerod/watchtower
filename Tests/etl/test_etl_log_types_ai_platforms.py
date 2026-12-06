"""The log line of a failed request of the Replicate models ETL names the type of the error, never its message.

The message of a request to the Replicate API repeats the address that was asked for, and an address can carry a credential
(T-394). ``requests.get`` is replaced: no request leaves, and no token is read (one is set for the test, a made-up one).
"""

import logging

import pytest

from src.etl.ai_platforms import replicate_models_etl as etl
from Tests.etl import etl_log_types_support as s

ADDRESS = "https://source.example.test/collections/trending"


@pytest.mark.parametrize(
    "error, said",
    [
        (s.http_error(ADDRESS, status=503), "HTTPError (HTTP 503)"),
        (s.http_error(ADDRESS, kind=etl.requests.ConnectionError), "ConnectionError"),
    ],
    ids=["a 503", "no answer"],
)
def test_a_failed_request_is_logged_by_its_type_and_status_never_by_its_message(monkeypatch, caplog, error, said):
    """The type of the error, and its HTTP status when it carries one: not the address, not the message."""
    monkeypatch.setenv(etl.ENV_KEY, "a token of a test")

    def refusing(url, **kwargs):
        raise error

    monkeypatch.setattr(etl.requests, "get", refusing)
    with caplog.at_level(logging.ERROR, logger=etl.logger.name):
        assert etl.fetch_replicate_trending() == []

    assert [line.message for line in s.loud(caplog, etl.logger.name)] == [f"Failed to fetch Replicate models: {said}"]
