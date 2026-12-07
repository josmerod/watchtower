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
from src.utils.logging import WatchtowerLogger, _NoAddressLines, _keep_the_addresses_of_urllib3_out

PROXIES = ["http://proxy1:8080", "http://proxy2:8080"]

ADDRESS = "https://example.invalid/path?key=NOT-A-REAL-KEY"  # made up, the key included: no request leaves this file
HOST = "example.invalid"
PATH = "/path"
KEY = "NOT-A-REAL-KEY"
ASKED = "/path?key=NOT-A-REAL-KEY"  # what the transport sees of the address: its path and its query
POOL = "urllib3.connectionpool"  # the logger the connection pool of urllib3 writes through
CONNECTION = "urllib3.connection"  # the logger of the connection of urllib3, which reads the answer of a request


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
    loggers = (POOL, COUNTER, CONNECTION)
    filters = {name: [type(one) for one in logging.getLogger(name).filters] for name in loggers}
    assert filters == {name: [_NoAddressLines] for name in loggers}  # the root was configured at import, as in every process of the project

    _keep_the_addresses_of_urllib3_out()

    assert {name: [type(one) for one in logging.getLogger(name).filters] for name in loggers} == filters


# --- the line of headers that cannot be parsed (T-433) ---
#
# The filter of T-423 dropped the lines of a retry and let through another line of the same library with the address in it. When
# ``http.client`` reads a defect in the headers of an answer, the connection of urllib3 logs at WARNING, under ``urllib3.connection``,
# «Failed to parse headers (url=…)»: the address of the request, key included, the headers as they came, and a traceback. The
# same filter drops it. Nothing doubles the library here: a connection whose socket is made up answers with bytes that are made
# up too, and ``http.client`` parses them.
#
# The line of the request itself is another matter. At DEBUG the pool writes «"GET /path?key=…" HTTP/1.1»: the address again,
# and no filter drops it. It does not reach the common log because the root logger sits at INFO and ``urllib3`` has no level of
# its own: the level is what keeps it out, and the last test of this section pins it.

HEADER_LINE = "Failed to parse headers (url="  # how the line begins; the address follows, its port written out
SAID_ADDRESS = f"https://{HOST}:443{ASKED}"  # the address as the lines of urllib3 hold it
REQUEST_LINE = f'https://{HOST}:443 "GET {ASKED} HTTP/1.1"'  # how the line of the request begins, at DEBUG under the pool
ANSWER = b"HTTP/1.1 200 OK\r\nX-Broken\r\nContent-Length: 0\r\n\r\n"  # made up: a header without a colon, which http.client reads with a defect


def _a_connection_that_answers(monkeypatch, answer: bytes) -> list[bytes]:
    """The pool builds a connection whose socket answers ``answer``, a made-up socket that keeps what was sent on it. Above the
    socket everything is the real code: ``http.client`` parses the bytes and urllib3 reads the headers. No request leaves."""

    class Socket:
        def sendall(self, data: bytes) -> None:
            sent.append(bytes(data))

        def makefile(self, *args, **kwargs) -> io.BytesIO:
            return io.BytesIO(answer)

        def settimeout(self, *args: object) -> None:
            pass

        def close(self) -> None:
            pass

    sent: list[bytes] = []

    def new_conn(pool):
        connection = pool.ConnectionCls(host=pool.host, port=pool.port, timeout=pool.timeout.connect_timeout)
        connection.sock = Socket()
        connection.is_verified = True  # the socket was never wrapped in TLS: without this the pool would warn
        return connection

    monkeypatch.setattr(urllib3.connectionpool.HTTPSConnectionPool, "_new_conn", new_conn)
    return sent


def _records_made_by(monkeypatch, name: str) -> list[logging.LogRecord]:
    """Every record the logger ``name`` hands over to be handled, before any filter reads it: what the library tried to write."""
    made: list[logging.LogRecord] = []
    handle = logging.Logger.handle

    def spying(logger: logging.Logger, record: logging.LogRecord) -> None:
        if logger.name == name:
            made.append(record)
        handle(logger, record)

    monkeypatch.setattr(logging.Logger, "handle", spying)
    return made


def test_the_line_of_headers_that_cannot_be_parsed_is_dropped_with_its_address_and_its_traceback(monkeypatch, caplog) -> None:
    """The case of the row: urllib3 wrote «Failed to parse headers (url=https://…:443/path?key=…)», a traceback under it, and
    nothing filtered ``urllib3.connection``. The record is still made; no handler reads it."""
    sent = _a_connection_that_answers(monkeypatch, ANSWER)
    made = _records_made_by(monkeypatch, CONNECTION)

    response = ProxyManager().get_session().get(ADDRESS, timeout=5)

    assert response.status_code == 200 and f"GET {ASKED} HTTP/1.1".encode() in b"".join(sent)  # the premise: the request went through the pool
    assert len(made) == 1 and made[0].levelname == "WARNING"  # the premise: the library writes one line for these headers, and the filter saw it
    assert made[0].getMessage().startswith(f"{HEADER_LINE}{SAID_ADDRESS}): "), made[0].getMessage()
    assert made[0].exc_info is not None, "a traceback goes with the line"
    assert [record.getMessage() for record in caplog.records if record.name == CONNECTION] == []
    assert HEADER_LINE not in caplog.text and "Traceback" not in caplog.text, caplog.text
    assert HOST not in caplog.text and PATH not in caplog.text and KEY not in caplog.text, caplog.text


@pytest.mark.parametrize(("logger", "level"), [("urllib3", logging.INFO), (CONNECTION, logging.DEBUG), (COUNTER, logging.DEBUG)])
def test_a_level_another_module_gives_urllib3_later_does_not_bring_the_header_line_back(monkeypatch, caplog, logger: str, level: int) -> None:
    """As with the lines of a retry: the record is dropped before any level is read. The pool at DEBUG is not among these levels:
    it would write its own line of the request, which only the level keeps out (the last test of this section)."""
    _a_connection_that_answers(monkeypatch, ANSWER)
    made = _records_made_by(monkeypatch, CONNECTION)

    with caplog.at_level(level, logger=logger):
        assert ProxyManager().get_session().get(ADDRESS, timeout=5).status_code == 200

    assert len(made) == 1 and made[0].levelname == "WARNING"  # the premise: the line was made
    assert HEADER_LINE not in caplog.text and "Traceback" not in caplog.text, caplog.text
    assert HOST not in caplog.text and PATH not in caplog.text and KEY not in caplog.text, caplog.text


class _Collector(logging.Handler):
    """A handler that keeps every record it is handed, at any level."""

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_under_the_configuration_of_the_root_logger_the_debug_line_of_the_pool_is_never_made(monkeypatch, caplog) -> None:
    """``configure_logging``, as the first ``get_logger`` of a process runs it, gives the root logger and its two handlers the
    level of the settings, INFO, and ``urllib3`` gets no level of its own. The pool writes at DEBUG the line of the request:
    there it is below the level and is never made, while a WARNING of the pool does reach the handlers."""
    sent = _a_connection_that_answers(monkeypatch, ANSWER)
    session = ProxyManager().get_session()
    root = logging.getLogger()
    level_before = root.level

    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(root, "handlers", [])  # the list the configuration fills; the handlers of pytest stay on the root's own list
            scoped.setattr(WatchtowerLogger, "_configured", False)
            WatchtowerLogger.configure_logging()

            assert root.level == logging.INFO
            assert [handler.level for handler in root.handlers] == [logging.INFO, logging.INFO], "the console and the file, at the level of the root"
            collector = _Collector()
            root.handlers[:] = [collector]  # what reaches the handlers of the root under this configuration, and nothing is written

            assert session.get(ADDRESS, timeout=5).status_code == 200 and f"GET {ASKED} HTTP/1.1".encode() in b"".join(sent)  # the request went through the pool

            logging.getLogger(POOL).warning("Connection pool is full, discarding connection: %s. Connection pool size: %s", HOST, 10)
            assert [record.getMessage() for record in collector.records] == [f"Connection pool is full, discarding connection: {HOST}. Connection pool size: 10"], "a WARNING of the pool reaches the handlers; the line of the request, at DEBUG, was never made"

        # The premise of the pin: with its logger at DEBUG the pool writes the line of the request, the address in it, and no filter drops it
        with caplog.at_level(logging.DEBUG, logger=POOL):
            session.get(ADDRESS, timeout=5)
        assert any(message.startswith(REQUEST_LINE) for message in (record.getMessage() for record in caplog.records if record.name == POOL)), caplog.text
    finally:
        root.setLevel(level_before)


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
