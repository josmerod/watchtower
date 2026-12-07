"""Proxy Manager for ETL processes.

Handles proxy rotation and session creation to avoid IP bans.
"""

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.config.settings import get_settings
from src.constants.etl import SCRAPER_DEFAULT_USER_AGENT
from src.utils.logging import get_logger

logger = get_logger(__name__)


class ProxyManager:
    """Manages proxy rotation and session creation."""

    def __init__(self, proxies: list[str] | None = None):
        self.settings = get_settings()
        self.proxies = proxies or self.settings.scraping.proxies
        self.current_proxy_index = 0

        if self.proxies:
            logger.info(f"Initialized ProxyManager with {len(self.proxies)} proxies.")
        else:
            logger.debug("ProxyManager initialized with no proxies (direct connection).")

    def get_proxy(self) -> dict | None:
        """Get a proxy dictionary for requests."""
        if not self.proxies:
            return None

        # Simple round-robin for now
        proxy_url = self.proxies[self.current_proxy_index]
        self.current_proxy_index = (self.current_proxy_index + 1) % len(self.proxies)

        return {
            "http": proxy_url,
            "https": proxy_url,
        }

    def get_session(self, retries: int = 3, backoff_factor: float = 2.0) -> requests.Session:
        """Get a configured requests.Session with proxy and retries.

        The transport of the session asks again on its own for a connection that breaks and for a 500, 502, 503 and 504,
        ``retries`` times, and never sleeps on a ``Retry-After`` header. A 429 it hands back at once (T-434): the answer is the
        caller's, to wait for, to skip or to fail on. The NOTE above the ``Retry`` holds the history of both rules.
        """
        session = requests.Session()

        # Configure Proxy
        proxies = self.get_proxy()
        if proxies:
            session.proxies.update(proxies)
            logger.debug(f"Session configured with proxy: {proxies['http'].split('@')[-1] if '@' in proxies['http'] else '***'}")

        # Configure Retries
        # NOTE (2026-09-16, `respect_retry_after_header=False`): OpenAlex sends a
        # Retry-After of up to ~9 h once its daily credit quota is exhausted, and
        # urllib3 sleeps the FULL header: the ETL hung at 0% CPU until the
        # orchestrator killed it (incidents 2026-09-15/16, openalex_etl TIMEOUT).
        # The header is never slept on, then: on a status the transport asks again
        # for, the backoff below applies instead and the request then raises. A
        # caller that wants to honour the header reads it from the answer itself.
        #
        # NOTE (T-434, 2026-12-07): a 429 is not retried by the transport. Until
        # then it stood in `status_forcelist` too: four attempts, 0, 4 and 8 s
        # apart, whatever the server asked for, ending in `RetryError`; no ETL on
        # this session could read a 429 nor the wait it asks for, and the 429
        # branches they wrote never ran. A 429 reaches the caller as it came: a
        # `requests.HTTPError` at `raise_for_status()`, with its response and its
        # headers, or the response for a caller that reads `status_code`. Whether
        # to wait, how long and how many times is the caller's business.
        #
        # The transport keeps its attempts and its backoff for a connection that
        # breaks and for a 500, 502, 503 and 504: `retries` times more. The first
        # new attempt comes at once and each wait after it doubles from
        # `backoff_factor * 2`: 4 s and 8 s with the defaults. A POST is never
        # asked again (`allowed_methods`).
        retry_strategy = Retry(
            total=retries,
            backoff_factor=backoff_factor,
            respect_retry_after_header=False,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        # standard headers
        session.headers.update({"User-Agent": SCRAPER_DEFAULT_USER_AGENT})

        return session
