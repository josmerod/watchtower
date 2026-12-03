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
        """Get a configured requests.Session with proxy and retries."""
        session = requests.Session()

        # Configure Proxy
        proxies = self.get_proxy()
        if proxies:
            session.proxies.update(proxies)
            logger.debug(f"Session configured with proxy: {proxies['http'].split('@')[-1] if '@' in proxies['http'] else '***'}")

        # Configure Retries
        # NOTE: respect_retry_after_header=False (2026-09-16). OpenAlex sends
        # Retry-After values of up to ~9h once the daily credit quota is
        # exhausted; urllib3 sleeps the FULL Retry-After, hanging the ETL at
        # 0% CPU until the orchestrator kills it (incidents 2026-09-15/16,
        # openalex_etl TIMEOUT). With this off, 429s get short exponential
        # backoff (2/4/8s) and then raise, so callers can skip-and-continue.
        retry_strategy = Retry(
            total=retries,
            backoff_factor=backoff_factor,
            respect_retry_after_header=False,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        # standard headers
        session.headers.update({"User-Agent": SCRAPER_DEFAULT_USER_AGENT})

        return session
