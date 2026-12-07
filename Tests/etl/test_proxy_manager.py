"""ProxyManager: the round robin over the configured proxies and the session it hands out (T-324).

Until T-324 these ran in ``Tests/verify_proxy_manager.py``, a script pytest never collected whose second half
called the real Microsiervos feed. No network here: the session is inspected, or used against a connection that
never opens. Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``);
no request leaves this file.
"""

import io
import logging
import time
from unittest.mock import MagicMock

import pytest
import requests
import urllib3

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news.microsiervos_etl import MicrosiervosETL
from src.etl.proxy_manager import ProxyManager
from src.utils.logging import _NoRetryLines, _keep_the_retry_lines_of_urllib3_out

PROXIES = ["http://proxy1:8080", "http://proxy2:8080"]

ADDRESS = "https://example.invalid/path?key=NOT-A-REAL-KEY"  # made up, the key included: no request leaves this file
HOST = "example.invalid"
PATH = "/path"
KEY = "NOT-A-REAL-KEY"
POOL = "urllib3.connectionpool"  # the logger the connection pool of urllib3 writes through


def test_the_proxies_take_turns() -> None:
    manager = ProxyManager(proxies=PROXIES)

    first = manager.get_proxy()

    assert first == {"http": PROXIES[0], "https": PROXIES[0]}
    assert [manager.get_proxy() for _ in range(3)] == [{"http": proxy, "https": proxy} for proxy in [PROXIES[1], PROXIES[0], PROXIES[1]]]


def test_a_session_carries_the_next_proxy_the_scraper_agent_and_the_retries() -> None:
    manager = ProxyManager(proxies=PROXIES)
    manager.get_proxy()  # the turn moves on with every session

    session = manager.get_session(retries=5)

    assert session.proxies == {"http": PROXIES[1], "https": PROXIES[1]}
    assert session.headers["User-Agent"] == SCRAPER_DEFAULT_USER_AGENT
    retry = session.get_adapter("https://example.invalid").max_retries
    assert retry.total == 5 and retry.respect_retry_after_header is False  # a long Retry-After never sleeps the ETL (2026-09-16)


def test_a_news_etl_gets_its_session_through_the_manager() -> None:
    etl = MicrosiervosETL()

    session = etl.http_session

    assert session.headers["User-Agent"] == SCRAPER_DEFAULT_USER_AGENT


# --- the lines of a retry of the transport (T-423) ---
#
# The session asks again on its own, three times. Each retry made urllib3 log a WARNING that ended with the path and the query
# string of the request, and a query string can carry a key: three times per request the key reached the common log. Two
# more lines of a retry say the address, at DEBUG: «Retry: …» from the pool and «Incremented Retry for (url=…)» from the
# object that counts the retries. The ETL's own line still says that the request failed, and the class of the error.

COUNTER = "urllib3.util.retry"  # the logger of the object of urllib3 that counts the retries
RETRY_LINES = ("Retrying", "Retry:", "Incremented Retry")  # how the three lines of a retry begin


def _connection_that_never_opens(monkeypatch) -> None:
    """Refuse every connection below ``requests``, where the transport decides whether to ask again. Nothing waits."""
    monkeypatch.setattr(urllib3.connection.HTTPSConnection, "_new_conn", MagicMock(side_effect=urllib3.exceptions.NewConnectionError(None, "connection refused")))
    monkeypatch.setattr(time, "sleep", MagicMock())


def _answered_with(status: int) -> urllib3.response.HTTPResponse:
    """What the connection answers, without a network: ``status``, which the transport asks again."""
    return urllib3.response.HTTPResponse(body=io.BytesIO(b""), headers={"Content-Length": "0"}, status=status, reason="Service Unavailable", preload_content=False, decode_content=False)


def test_a_retry_of_the_transport_writes_no_line_with_the_address_nor_the_key(monkeypatch, caplog) -> None:
    """The case of the row: the WARNING of urllib3, once per retry, said «Retrying (…) after connection broken by …» and ended
    with the address. The error of the request still repeats it: that is what ``error_text`` keeps out of every line.

    What remains, at DEBUG, names the host and the port of a new connection and never the path.
    """
    _connection_that_never_opens(monkeypatch)

    with caplog.at_level(logging.DEBUG, logger=POOL), caplog.at_level(logging.DEBUG, logger=COUNTER):  # both at DEBUG: every line of theirs is seen
        with pytest.raises(requests.exceptions.ConnectionError) as failed:
            ProxyManager().get_session().get(ADDRESS, timeout=5)

    assert HOST in str(failed.value) and KEY in str(failed.value)  # the premise: the error of the request repeats the address, the key included
    said = [record.getMessage() for record in caplog.records]
    assert "Retrying" not in caplog.text, said  # the word of the pool's WARNING, wherever a record holds it
    assert not [message for message in said if message.startswith(RETRY_LINES)], said
    assert ADDRESS not in caplog.text and PATH not in caplog.text and KEY not in caplog.text, said


@pytest.mark.parametrize(("logger", "level"), [("urllib3", logging.INFO), ("urllib3", logging.DEBUG), (POOL, logging.DEBUG), (COUNTER, logging.DEBUG)])
def test_a_level_another_module_gives_urllib3_later_does_not_bring_the_line_back(monkeypatch, caplog, logger: str, level: int) -> None:
    """Two ETLs lower ``urllib3`` to INFO, and a module may raise it, or one of its loggers, to DEBUG. The line is dropped before any level is read."""
    _connection_that_never_opens(monkeypatch)

    with caplog.at_level(level, logger=logger):
        with pytest.raises(requests.exceptions.ConnectionError):
            ProxyManager().get_session().get(ADDRESS, timeout=5)

    said = [record.getMessage() for record in caplog.records]
    assert "Retrying" not in caplog.text, said  # the word of the pool's WARNING, wherever a record holds it
    assert not [message for message in said if message.startswith(RETRY_LINES)], said
    assert PATH not in caplog.text and KEY not in caplog.text, said


def test_the_line_of_a_retry_after_a_status_that_says_to_ask_again_is_dropped_too(monkeypatch, caplog) -> None:
    """A 503 is asked again by the transport. Before each new attempt the pool logs at DEBUG «Retry: /path?key=…»: the same address."""
    monkeypatch.setattr(urllib3.connectionpool.HTTPSConnectionPool, "_make_request", lambda pool, conn, method, url, **kwargs: _answered_with(503))
    monkeypatch.setattr(time, "sleep", MagicMock())

    with caplog.at_level(logging.DEBUG, logger=POOL):
        with pytest.raises(requests.exceptions.RetryError):
            ProxyManager().get_session().get(ADDRESS, timeout=5)

    said = [record.getMessage() for record in caplog.records]
    assert not [message for message in said if message.startswith("Retry:")], said
    assert ADDRESS not in caplog.text and PATH not in caplog.text and KEY not in caplog.text, said


def test_another_line_of_the_pool_still_reaches_the_handlers(caplog) -> None:
    """The filter drops the lines of a retry and nothing else. The pool says when it is full and discards connections: worth reading, and it stays."""
    with caplog.at_level(logging.WARNING, logger=POOL):
        logging.getLogger(POOL).warning("Connection pool is full, discarding connection: %s. Connection pool size: %s", "example.invalid", 10)

    assert [record.getMessage() for record in caplog.records] == ["Connection pool is full, discarding connection: example.invalid. Connection pool size: 10"]


def test_the_filter_sits_once_on_each_logger_even_if_the_root_is_configured_again() -> None:
    """``configure_logging`` may run again in a process. One filter per logger, never a pile of them."""
    filters = {name: [type(one) for one in logging.getLogger(name).filters] for name in (POOL, COUNTER)}
    assert filters == {POOL: [_NoRetryLines], COUNTER: [_NoRetryLines]}  # the root was configured at import, as in every process of the project

    _keep_the_retry_lines_of_urllib3_out()

    assert {name: [type(one) for one in logging.getLogger(name).filters] for name in (POOL, COUNTER)} == filters
