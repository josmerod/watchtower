"""The Reddit JSON API through an OAuth "script" app (T-260).

Reddit has answered neither the RSS feeds nor the keyless JSON endpoint from the server since 2026-11-17,
and the Reddit files have been critical since. The user's free "script" app reads the JSON API with OAuth
(https://github.com/reddit-archive/reddit/wiki/oauth2, "Application Only OAuth"):

- Token: ``POST https://www.reddit.com/api/v1/access_token`` with HTTP Basic ``client_id:client_secret`` and
  the body ``grant_type=client_credentials``. A script app needs no scope to read public listings. It lasts an
  hour; a :class:`RedditOAuthClient` asks for it once and keeps it, so a run spends one token.
- Listings: ``GET https://oauth.reddit.com/r/<subreddit>/new`` with ``Authorization: Bearer <token>``, pages of
  100 through the ``after`` cursor.
- The rules: a User-Agent that says what the tool is and who wrote it (never the one of the HTTP library), a
  budget per app of about 100 requests a minute (the ETL's pacing stays far below it), one new token and one
  retry on a 401 per run, one back-off and one retry on a 429, and a 403 never retried.

``REDDIT_CLIENT_ID`` and ``REDDIT_CLIENT_SECRET`` are the user's, from the environment. Without both
:func:`client_from_env` is ``None`` and the ETL stays on RSS. Nothing here logs or raises a credential or a
token: an error names the group, the status and the class of the failure.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, quote

import requests

import src
from src.utils.logging import get_logger

logger = get_logger("RedditOAuth")

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
OAUTH_API_BASE = "https://oauth.reddit.com"
# What one listing page holds at most on Reddit, and what a run asks for.
DEFAULT_LIMIT = 100
REQUEST_TIMEOUT_SECONDS = 10
# The back-off of the RSS path on a 429: a minute, once. ``x-ratelimit-reset`` only shortens it.
RATE_LIMIT_BACKOFF_SECONDS = 60.0
# Between the pages of one listing, the pause the ETL always kept between pages.
PAGE_DELAY_SECONDS = 1.0
# What Reddit gives a token when it says nothing, and how long before its end it is asked again.
DEFAULT_TOKEN_LIFETIME_SECONDS = 3600.0
TOKEN_EXPIRY_MARGIN_SECONDS = 60.0


class RedditOAuthError(Exception):
    """The JSON API could not be read for a group; the caller falls back to RSS for it. The message holds no credential."""


def build_user_agent(client_id: str) -> str:
    """``REDDIT_USER_AGENT`` when the user set one, else Reddit's form built from the app and the project.

    ``<platform>:<app id>:<version string> (by /u/<username>)``: ``script`` is Reddit's name for this kind of
    app, the app id joins the project name and the client id, and the username falls back to the project's
    handle. The user who wants his own username there sets the whole string.
    """
    override = os.environ.get("REDDIT_USER_AGENT", "").strip()
    if override:
        return override
    return f"script:watchtower.{client_id}:v{src.__version__} (by /u/watchtower)"


def client_from_env(**kwargs: Any) -> RedditOAuthClient | None:
    """A client from ``REDDIT_CLIENT_ID`` and ``REDDIT_CLIENT_SECRET``, or ``None`` without both (a blank value is a missing one)."""
    client_id = os.environ.get("REDDIT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("REDDIT_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return None
    return RedditOAuthClient(client_id, client_secret, **kwargs)


def _access_token(response: Any) -> tuple[str, float]:
    """The token and its lifetime from a token answer: JSON, as asked, or the form-encoded body Reddit sends otherwise."""
    try:
        payload = response.json()
    except ValueError:
        fields = parse_qs(getattr(response, "text", "") or "")
        token = (fields.get("access_token") or [""])[0]
        try:
            return token, float((fields.get("expires_in") or [DEFAULT_TOKEN_LIFETIME_SECONDS])[0])
        except (TypeError, ValueError):
            return token, DEFAULT_TOKEN_LIFETIME_SECONDS
    if not isinstance(payload, dict):
        return "", DEFAULT_TOKEN_LIFETIME_SECONDS
    try:
        lifetime = float(payload.get("expires_in") or DEFAULT_TOKEN_LIFETIME_SECONDS)
    except (TypeError, ValueError):
        lifetime = DEFAULT_TOKEN_LIFETIME_SECONDS
    return str(payload.get("access_token") or ""), lifetime


def _parse_listing(response: Any, subreddit: str) -> tuple[list[dict[str, Any]], str | None]:
    """The ``data`` of the link children of a listing page, and the cursor of the next page (``None`` at the end)."""
    try:
        payload = response.json()
    except ValueError:
        raise RedditOAuthError(f"r/{subreddit}: the answer is not JSON") from None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise RedditOAuthError(f"r/{subreddit}: the answer holds no listing")
    children = [child["data"] for child in data.get("children") or [] if isinstance(child, dict) and child.get("kind") == "t3" and isinstance(child.get("data"), dict)]
    return children, data.get("after") or None


def _backoff_seconds(response: Any) -> float:
    """The ETL's minute, shortened to what ``x-ratelimit-reset`` announces when it is shorter: never longer."""
    try:
        reset = float(response.headers.get("x-ratelimit-reset", ""))
    except (AttributeError, KeyError, TypeError, ValueError):
        return RATE_LIMIT_BACKOFF_SECONDS
    return min(RATE_LIMIT_BACKOFF_SECONDS, max(1.0, reset))


class RedditOAuthClient:
    """One token per instance: the ETL builds one per run. A 401 gets one new token and one retry per run."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        user_agent: str | None = None,
        http: Any = requests,
        sleeper: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self.user_agent = user_agent or build_user_agent(client_id)
        self._http = http
        # Looked up here, not as a default value: a test that replaces time.sleep before the run is heard.
        self._sleep = sleeper if sleeper is not None else time.sleep
        self._clock = clock if clock is not None else time.monotonic
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lifetime = DEFAULT_TOKEN_LIFETIME_SECONDS - TOKEN_EXPIRY_MARGIN_SECONDS
        self._refreshed = False
        self._token_failure: str | None = None

    def fetch_new(self, subreddit: str, *, limit: int = DEFAULT_LIMIT, max_pages: int = 1, stop_at: str | None = None) -> list[dict[str, Any]]:
        """The newest posts of r/<subreddit>: the ``data`` of each link, newest first.

        One page of ``limit`` posts, up to ``max_pages`` in all: the next page is asked while the listing
        names a cursor and ``stop_at`` (the fullname of the newest post the last run knew) has not come up.
        A page is kept whole even where it holds ``stop_at``, so the file always carries the newest posts.

        Raises:
            RedditOAuthError: when the token or the listing could not be had; the caller falls back to RSS.
        """
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        after: str | None = None
        for page in range(max_pages):
            children, cursor = self._page(subreddit, limit, after)
            for child in children:
                name = str(child.get("name") or "")
                if name not in seen:
                    seen.add(name)
                    posts.append(child)
            if not children or not cursor or (stop_at and any(child.get("name") == stop_at for child in children)):
                break
            after = cursor
            if page < max_pages - 1:
                self._sleep(PAGE_DELAY_SECONDS)
        return posts

    def _page(self, subreddit: str, limit: int, after: str | None) -> tuple[list[dict[str, Any]], str | None]:
        """One listing page: a 401 gets the run's new token and one retry, a 429 its back-off and one retry, anything else raises."""
        backed_off = False
        while True:
            try:
                response = self._get(subreddit, limit, after)
            except requests.RequestException as exc:
                raise RedditOAuthError(f"r/{subreddit}: {type(exc).__name__}") from None
            status = response.status_code
            if status == 200:
                return _parse_listing(response, subreddit)
            if status == 401 and not self._refreshed:
                self._refreshed = True
                logger.warning(f"r/{subreddit} answered 401: getting a new token, once this run")
                self._token = None
                self._bearer()
                continue
            if status == 429 and not backed_off:
                backed_off = True
                wait = _backoff_seconds(response)
                logger.warning(f"r/{subreddit} answered 429: waiting {wait:g} s, once")
                self._sleep(wait)
                continue
            raise RedditOAuthError(f"r/{subreddit}: HTTP {status}")

    def _get(self, subreddit: str, limit: int, after: str | None) -> Any:
        params: dict[str, Any] = {"limit": limit}
        if after:
            params["after"] = after
        return self._http.get(
            f"{OAUTH_API_BASE}/r/{quote(subreddit, safe='')}/new", params=params, headers={"User-Agent": self.user_agent, "Authorization": f"Bearer {self._bearer()}"}, timeout=REQUEST_TIMEOUT_SECONDS
        )

    def _bearer(self) -> str:
        """The token of this run, asked for again only when it ran out; once the request failed, it is not repeated."""
        if self._token_failure:
            raise RedditOAuthError(self._token_failure)
        if self._token is None or self._clock() >= self._token_expires_at:
            self._token = self._request_token()
            self._token_expires_at = self._clock() + self._token_lifetime
        return self._token

    def _request_token(self) -> str:
        """One token request as Reddit wants it for a script app; the secret travels in the header, never in the body."""
        try:
            response = self._http.post(
                TOKEN_URL,
                auth=(self._client_id, self._client_secret),
                data={"grant_type": "client_credentials"},
                headers={"User-Agent": self.user_agent, "Accept": "application/json"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise self._token_failure_now(f"the token request failed ({type(exc).__name__})") from None
        if response.status_code != 200:
            raise self._token_failure_now(f"the token request answered HTTP {response.status_code}")
        token, lifetime = _access_token(response)
        if not token:
            raise self._token_failure_now("the token response holds no access token")
        self._token_lifetime = max(0.0, lifetime - TOKEN_EXPIRY_MARGIN_SECONDS)
        logger.info(f"Reddit OAuth: token obtained, it expires in {lifetime:g} s")
        return token

    def _token_failure_now(self, message: str) -> RedditOAuthError:
        """Remember why the token could not be had: the rest of the run goes to RSS without asking Reddit again."""
        self._token_failure = message
        return RedditOAuthError(message)
