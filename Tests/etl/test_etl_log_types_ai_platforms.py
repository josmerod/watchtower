"""The log line of a failed request of the Replicate models ETL names the type of the error, never its message.

The message of a request to the Replicate API repeats the address that was asked for, and an address can carry a credential
(T-394). ``requests.get`` is replaced: no request leaves, and no token is read (one is set for the test, a made-up one).

Since ``9a1ce970`` a failed request fails the run: ``fetch_replicate_trending`` raises its own ``ReplicateError``, built from
the type of the request error alone, and ``main()`` says it in one line and ends with the exit code 1. The line of the wrapper
quotes that error and no other, so T-410 leaves it as it is. What it says today is pinned here: the type, and neither the
address nor the key nor the message of the request.
"""

import logging

import pytest

from src.etl.ai_platforms import replicate_models_etl as etl
from Tests.etl import etl_log_types_support as s

ADDRESS = "https://example.invalid/v1/collections/trending?key=NOT-A-REAL-KEY"  # made up, and so is its key
TOKEN = "NOT-A-REAL-KEY"  # made up, as the address is


@pytest.mark.parametrize(
    "error, said",
    [
        (s.http_error(ADDRESS, status=503), "no answer (HTTPError)"),
        (s.http_error(ADDRESS, kind=etl.requests.ConnectionError), "no answer (ConnectionError)"),
    ],
    ids=["a 503", "no answer"],
)
def test_a_failed_request_fails_the_run_and_its_line_names_the_type_never_its_message(monkeypatch, caplog, tmp_path, error, said):
    """The exit code 1, and one line that names the type of the error: not the address, not the key, not the message, no traceback."""
    monkeypatch.setenv(etl.ENV_KEY, TOKEN)
    monkeypatch.setattr(etl, "get_project_root", lambda: str(tmp_path))  # nothing of the run goes near data/

    def refusing(url, **kwargs):
        raise error

    monkeypatch.setattr(etl.requests, "get", refusing)
    with caplog.at_level(logging.ERROR, logger=etl.logger.name), pytest.raises(SystemExit) as stopped:
        etl.main()

    assert stopped.value.code == 1
    loud = s.loud(caplog, etl.logger.name)
    assert [line.message for line in loud] == [f"Replicate models ETL failed: {said}"]
    assert not any(line.traceback for line in loud)
    assert "example" not in caplog.text and TOKEN not in caplog.text and "Server Error" not in caplog.text
