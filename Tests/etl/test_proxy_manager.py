"""ProxyManager: the round robin over the configured proxies and the session it hands out (T-324).

Until T-324 these ran in ``Tests/verify_proxy_manager.py``, a script pytest never collected whose second half
called the real Microsiervos feed. No network here: the session is inspected, or used against a connection that
never opens. Every address is made up (``https://example.invalid/...``) and so is its key (``NOT-A-REAL-KEY``);
no request leaves this file.

Since T-434 the session does not ask again through a 429: the connection pool of urllib3 answers from a status, below
``requests``, where the transport decides whether to ask again, and two ETLs on this session are run through it.
"""

import io
import json
import logging
import time
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
import urllib3

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.expanded.github_analytics_etl import GithubAnalyticsETL
from src.etl.expanded.openalex_etl import OpenAlexETL
from src.etl.news.microsiervos_etl import MicrosiervosETL
from src.etl.proxy_manager import ProxyManager
from src.utils.logging import _NoRetryLines, _keep_the_retry_lines_of_urllib3_out

PROXIES = ["http://proxy1:8080", "http://proxy2:8080"]

ADDRESS = "https://example.invalid/path?key=NOT-A-REAL-KEY"  # made up, the key included: no request leaves this file
HOST = "example.invalid"
PATH = "/path"
KEY = "NOT-A-REAL-KEY"
ASKED = "/path?key=NOT-A-REAL-KEY"  # what the transport sees of the address: its path and its query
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
    assert retry.status_forcelist == [500, 502, 503, 504]  # asked again by the transport: a 5xx and a broken connection, never a 429 (T-434)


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


def _answered_with(status: int, retry_after: str | None = None, body: bytes = b"", content_type: str | None = None) -> urllib3.response.HTTPResponse:
    """What the connection answers, without a network: ``status``, which the transport may ask again; a header and a body when a test wants them."""
    headers = {"Content-Length": str(len(body))}
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    if content_type is not None:
        headers["Content-Type"] = content_type
    reason = "OK" if status < 400 else "Service Unavailable"
    return urllib3.response.HTTPResponse(body=io.BytesIO(body), headers=headers, status=status, reason=reason, preload_content=False, decode_content=False)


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


# --- a 429 is the caller's to handle (T-434) ---
#
# Until T-434 a 429 stood in ``status_forcelist``: the transport asked again three times on its own, 0, 4 and 8 s apart, whatever the
# server said, and ended in ``RetryError``. No ETL on this session could read a 429 nor the ``Retry-After`` it came with, and the branches
# they wrote for one never ran. A 429 is left to the caller now; a 5xx and a broken connection keep the attempts of the transport.


def _no_waiting(monkeypatch) -> MagicMock:
    """``time.sleep``, doubled: the seconds a wait would last are read in its calls, and nothing waits."""
    sleep = MagicMock()
    monkeypatch.setattr(time, "sleep", sleep)
    return sleep


def _the_pool_answers(monkeypatch, answer) -> list[str]:
    """Make the connection pool of urllib3 answer through ``answer(asked)``, a fresh response each time. Returns what each request asked for."""
    asked: list[str] = []

    def make_request(pool, conn, method, url, **kwargs):
        asked.append(url)
        return answer(url)

    monkeypatch.setattr(urllib3.connectionpool.HTTPSConnectionPool, "_make_request", make_request)
    return asked


@pytest.mark.parametrize("retry_after", [None, "30", "3600"], ids=["without Retry-After", "Retry-After of 30 s", "Retry-After of an hour"])
def test_a_429_is_not_asked_again_and_reaches_the_caller_as_it_came(monkeypatch, retry_after: str | None) -> None:
    """The transport asked again through a 429 four times and raised ``RetryError``: the caller had neither the status nor the header.
    One request now. The answer is the caller's, with its headers, and ``raise_for_status()`` raises an ``HTTPError`` that carries it."""
    sleep = _no_waiting(monkeypatch)
    asked = _the_pool_answers(monkeypatch, lambda url: _answered_with(429, retry_after))

    response = ProxyManager().get_session().get(ADDRESS, timeout=5)

    assert asked == [ASKED]  # one request: nobody asked again behind the caller's back
    assert sleep.call_count == 0
    assert response.status_code == 429 and response.headers.get("Retry-After") == retry_after  # the header is there for a caller that reads it
    with pytest.raises(requests.exceptions.HTTPError) as refused:
        response.raise_for_status()
    assert refused.value.response is response and refused.value.response.status_code == 429


def test_a_503_is_still_asked_again_by_the_transport_on_its_backoff(monkeypatch) -> None:
    """What stays: a 503 is asked again three times, nothing before the second attempt and then four and eight seconds, and the fourth answer is read."""
    sleep = _no_waiting(monkeypatch)
    statuses = iter([503, 503, 503, 200])
    asked = _the_pool_answers(monkeypatch, lambda url: _answered_with(next(statuses, 200)))

    response = ProxyManager().get_session().get(ADDRESS, timeout=5)

    assert asked == [ASKED, ASKED, ASKED, ASKED]
    assert [slept.args[0] for slept in sleep.call_args_list] == [4.0, 8.0]
    assert response.status_code == 200


def test_the_transport_never_sleeps_on_a_retry_after_header(monkeypatch) -> None:
    """The NOTE of 2026-09-16: OpenAlex asks for hours once its quota is used, and urllib3 sleeps the whole header unless it is told not to.
    A 503 that carries one is asked again on the backoff alone."""
    session = ProxyManager().get_session()
    sleep = _no_waiting(monkeypatch)
    asked = _the_pool_answers(monkeypatch, lambda url: _answered_with(503, "3600"))

    with pytest.raises(requests.exceptions.RetryError):
        session.get(ADDRESS, timeout=5)

    assert asked == [ASKED] * 4  # the attempts of the transport stay, for a 5xx
    assert [slept.args[0] for slept in sleep.call_args_list] == [4.0, 8.0]  # and never the hour the header asks for
    assert session.get_adapter(ADDRESS).max_retries.respect_retry_after_header is False


# What two ETLs on this session see of a 429. OpenAlex catches the error of the request, concept by concept, and goes on with the next one;
# GitHub Analytics reads the status of its search and, on a 403 or a 429, falls back to the trending page. With the transport asking again
# behind them, what reached OpenAlex was the ``RetryError``, through ``except Exception`` alone, and nothing reached GitHub Analytics: the
# platform failed. The 429 reaches both now. Their addresses are the real ones of the modules: every request stops at the doubled pool.

TRENDING_PAGE = '<html><body><article><h2 class="h3"><a href="/someone/somelib" class="Link">someone / somelib</a></h2></article></body></html>'  # made up, as the repository it shows
A_WORK = {"results": [{"id": "https://openalex.org/W2", "title": "A work", "type": "preprint", "publication_year": 2026, "cited_by_count": 3, "authorships": []}]}


def test_openalex_skips_the_concept_that_answered_429_and_goes_on_with_the_next(monkeypatch, caplog) -> None:
    """The first concept is answered 429, with the delay OpenAlex asks for once its quota is used; the second answers a work."""

    def answer(url: str):
        concept = parse_qs(urlsplit(url).query)["filter"][0].removeprefix("default.search:")
        return _answered_with(429, "32400") if concept == "a" else _answered_with(200, body=json.dumps(A_WORK).encode("utf-8"), content_type="application/json")

    sleep = _no_waiting(monkeypatch)
    asked = _the_pool_answers(monkeypatch, answer)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    etl = OpenAlexETL(concepts=["a", "b"])

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        works = etl.extract()

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "Rate limited by OpenAlex API"),  # the line of its 429, which never ran before T-434
        ("ERROR", "Failed to fetch concept 'a': HTTPError 429"),  # ``extract`` catches the error of the request and goes on
    ]
    assert len(asked) == 2 and sleep.call_count == 0  # one request per concept: twelve seconds sooner than the transport's retries
    assert [work["concepts"] for work in works] == [["b"]]
    assert (etl.api_metrics.failed_requests, etl.api_metrics.successful_requests) == (1, 1)


def test_github_analytics_reads_the_429_of_its_search_and_falls_back_to_the_trending_page(monkeypatch, caplog) -> None:
    """The search of GitHub answers 429: the ETL warns and reads the trending page, the way it wrote for that answer and never took."""
    sleep = _no_waiting(monkeypatch)
    asked = _the_pool_answers(monkeypatch, lambda url: _answered_with(429) if "/search/repositories" in url else _answered_with(200, body=TRENDING_PAGE.encode("utf-8"), content_type="text/html; charset=utf-8"))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    etl = GithubAnalyticsETL(platforms=["github_search"], languages=["python"])

    with caplog.at_level(logging.WARNING, logger=etl.logger.name):
        repos = etl.extract()

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [("WARNING", "GitHub Search API rate-limited; falling back to GitHub Trending HTML")]
    assert [urlsplit(url).path for url in asked] == ["/search/repositories", "/trending/python"] and sleep.call_count == 0  # one request each
    assert [(repo["full_name"], repo["data_source"]) for repo in repos] == [("someone/somelib", "github_trending_html")]
    assert etl.metrics.errors_detail == []  # the platform did not fail: it took its other way
