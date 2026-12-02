"""ProxyManager: the round robin over the configured proxies and the session it hands out (T-324).

Until T-324 these ran in ``Tests/verify_proxy_manager.py``, a script pytest never collected whose second half
called the real Microsiervos feed. No network here: the session is inspected, never used.
"""

from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.etl.news.microsiervos_etl import MicrosiervosETL
from src.etl.proxy_manager import ProxyManager

PROXIES = ["http://proxy1:8080", "http://proxy2:8080"]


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
